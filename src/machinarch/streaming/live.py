"""Score the durable, finalized collector log in event-time order."""

import asyncio
import sqlite3
from collections import OrderedDict, deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Annotated, Literal

from pydantic import Field

from machinarch.learning.artifacts import SHA
from machinarch.learning.detectors import DetectorId
from machinarch.learning.features import Feature, Observation
from machinarch.learning.pipeline import causal_engine
from machinarch.learning.protocol import DatasetKind
from machinarch.neural.model import NeuralModel
from machinarch.streaming.alarms import Alarm, AlarmState
from machinarch.streaming.controller import HISTORY, ServiceError
from machinarch.streaming.engine import ScoringProgress, attribution_names, score_pairs
from machinarch.streaming.registry import Loaded, Registry, RunId
from machinarch.telemetry.acquire import DatasetError, Manifest
from machinarch.telemetry.intake import MAX_PAGE, DeviceID, EventMS, History, Intake, IntakeError
from machinarch.telemetry.metropt import CHANNEL_NAMES, Quality, Regime

INPUTS = CHANNEL_NAMES[:9]
QUALITY = {
    "valid": Quality.VALID,
    "missing": Quality.MISSING,
    "invalid_digital": Quality.INVALID_DIGITAL,
    "out_of_range": Quality.OUT_OF_RANGE,
}


class MonitorRequest(Manifest):
    device: DeviceID
    dataset: DatasetKind
    run: RunId | None = None
    detector: Annotated[DetectorId, Field(strict=False)] | None = None


class Binding(MonitorRequest):
    run_manifest_sha256: SHA
    model_sha256: SHA


class LiveScore(Manifest):
    event_ms: EventMS
    position: int
    regime: Regime
    flatline_mask: int
    score: float | None
    reason: str | None
    attribution: dict[str, float] | None
    incident_state: AlarmState


class MonitorStatus(Manifest):
    binding: Binding | None
    status: Literal["catching_up", "following", "degraded"]
    problem: str | None = None
    position: int = 0
    finalized: int = 0
    scored: int = 0
    unscorable: int = 0
    threshold: float | None = None
    items: tuple[LiveScore, ...] = ()
    incidents: tuple[Alarm, ...] = ()


def _binding(request: MonitorRequest, loaded: Loaded) -> Binding:
    hashes = loaded.artifacts
    return Binding(
        device=request.device,
        dataset=request.dataset,
        run=loaded.run,
        detector=loaded.model.kind,
        run_manifest_sha256=loaded.run_digest.sha256,
        model_sha256=(hashes.get("metadata") or hashes["model.json"]).sha256,
    )


class LiveScoring:
    def __init__(self, binding: Binding, loaded: Loaded, page: History) -> None:
        profile = page.device.profile
        if profile.cadence_ms != loaded.cadence * 1000 or not set(INPUTS) <= profile.signals.keys():
            raise ServiceError("incompatible_monitor_profile")
        if loaded.threshold is None:
            raise ServiceError("monitor_threshold_unavailable")
        self.binding, self.loaded = binding, loaded
        loaded.model.reset()
        self.engine = causal_engine(
            loaded.data.protocol, loaded.cadence, temporal=isinstance(loaded.model, NeuralModel)
        )
        self.progress = ScoringProgress(loaded)
        self.after_ms = 0
        self.items: deque[LiveScore] = deque(maxlen=MAX_PAGE)
        self.incidents: OrderedDict[int, Alarm] = OrderedDict()

    def _pairs(self, page: History) -> Iterator[tuple[Observation, Feature]]:
        for position, item in enumerate(page.items, self.progress.position + 1):
            values = tuple(item.readings[name].value for name in INPUTS)
            codes = tuple(QUALITY[item.readings[name].status] for name in INPUTS)
            reason = None
            if any(code > Quality.MISSING for code in codes):
                reason = "invalid_measurement"
            elif Quality.MISSING in codes:
                reason = "missing_measurement"
            if item.event_ms % 1000 and reason is None:
                reason = "unsupported_clock_precision"
            observation = Observation(
                position, item.event_ms // 1000, values[:7], values[7], values[8], reason
            )
            feature = self.engine.update(observation)
            if reason is not None and feature.reason != reason:
                feature = replace(feature, reason=reason)
            yield observation, feature

    def update(self, page: History) -> MonitorStatus:
        # A fixed single-row inference shape makes results independent of the
        # collector's batch boundaries and the timing of recovery.
        rows = score_pairs(self.loaded, self._pairs(page), 1)
        for item, row in zip(page.items, rows, strict=True):
            frame = self.progress.consume(row)
            self.after_ms = item.event_ms
            alarms = frame.incidents
            if self.progress.alarm.pending is not None:
                alarms = (*alarms, self.progress.alarm.pending)
            for alarm in alarms:
                self.incidents[alarm.id] = alarm
                if len(self.incidents) > HISTORY:
                    self.incidents.popitem(last=False)
            self.items.append(
                LiveScore(
                    event_ms=item.event_ms,
                    position=frame.index,
                    regime=row.feature.regime,
                    flatline_mask=row.feature.flatline_mask,
                    score=row.score,
                    reason=row.reason,
                    attribution=(
                        dict(
                            zip(
                                attribution_names(self.loaded.model.kind),
                                row.attribution,
                                strict=True,
                            )
                        )
                        if row.attribution is not None
                        else None
                    ),
                    incident_state=frame.incident_state,
                )
            )
        return self.snapshot(page.device.finalized)

    def snapshot(self, finalized: int) -> MonitorStatus:
        return MonitorStatus(
            binding=self.binding,
            status="catching_up" if self.progress.position < finalized else "following",
            position=self.progress.position,
            finalized=finalized,
            scored=self.progress.scored,
            unscorable=self.progress.unscorable,
            threshold=self.loaded.threshold,
            items=tuple(self.items),
            incidents=tuple(self.incidents.values()),
        )


class Monitor:
    def __init__(self, registry: Registry) -> None:
        self.registry = registry
        self.store = Intake(registry.work_root)
        self.active: LiveScoring | None = None
        self.status: MonitorStatus | None = None

    def attach(self, request: MonitorRequest) -> MonitorStatus:
        page = self.store.history(request.device, 0, 1)
        loaded = self.registry.load(request.dataset, request.run, request.detector, "cpu")
        binding = _binding(request, loaded)
        if self.active is not None and binding == self.active.binding and self.status is not None:
            return self.status
        active = LiveScoring(binding, loaded, page)
        self.store.set_monitor_binding(binding.model_dump_json())
        self.active = active
        self.status = active.snapshot(page.device.finalized)
        return self.status

    def detach(self) -> None:
        if self.store.monitor_binding() is not None:
            self.store.set_monitor_binding(None)
        self.active = self.status = None

    def tick(self) -> bool:
        binding = self.active.binding if self.active is not None else None
        try:
            if self.active is None:
                saved = self.store.monitor_binding()
                if saved is None:
                    self.status = None
                    return False
                binding = Binding.model_validate_json(saved)
                loaded = self.registry.load(binding.dataset, binding.run, binding.detector, "cpu")
                if _binding(binding, loaded) != binding:
                    raise ServiceError("monitor_artifact_changed")
                page = self.store.history(binding.device, 0, MAX_PAGE)
                self.active = LiveScoring(binding, loaded, page)
            else:
                page = self.store.history(
                    self.active.binding.device, self.active.after_ms, MAX_PAGE
                )
            self.status = self.active.update(page)
            return self.status.status == "catching_up"
        except (DatasetError, IntakeError, OSError, RuntimeError, ValueError, sqlite3.Error) as err:
            code = (
                err.code if isinstance(err, (ServiceError, IntakeError)) else "monitor_unavailable"
            )
            if isinstance(err, sqlite3.OperationalError) and err.sqlite_errorcode in {
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            }:
                # Intake reads happen before any state advances.
                return False
            self.active = None
            self.status = MonitorStatus(binding=binding, status="degraded", problem=code)
            return False

    async def follow(self, worker: ThreadPoolExecutor) -> None:
        loop = asyncio.get_running_loop()
        while True:
            catching_up = await loop.run_in_executor(worker, self.tick)
            degraded = self.status is not None and self.status.status == "degraded"
            await asyncio.sleep(0.05 if catching_up else 10 if degraded else 1)
