"""Bounded artifact, case and equipment operations for the engineering workstation."""

import asyncio
import json
from collections import deque
from collections.abc import Callable
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field, JsonValue
from starlette.requests import ClientDisconnect

from machinarch.config import ResourceLimits
from machinarch.learning.artifacts import SHA
from machinarch.learning.cmapss import REGIMES
from machinarch.learning.detectors import DetectorId
from machinarch.learning.equipment import Layout
from machinarch.learning.equipment_artifact import load
from machinarch.learning.equipment_runs import ALL, Benchmark
from machinarch.learning.protocol import DatasetKind, frozen_protocol
from machinarch.learning.runs import _real_events
from machinarch.learning.synthetic import events
from machinarch.streaming import evidence
from machinarch.streaming.alarms import Alarm
from machinarch.streaming.contract import Identity
from machinarch.streaming.controller import Service, ServiceError, Session
from machinarch.streaming.engine import Cursor, attribution_names, telemetry_snapshot
from machinarch.streaming.registry import DEFAULT_RUNS, Loaded, PartitionName
from machinarch.telemetry import ChannelId
from machinarch.telemetry.acquire import (
    ARCHIVE_LIMIT,
    DatasetError,
    Manifest,
    read_manifest,
    registry,
)
from machinarch.telemetry.local import (
    IDENTIFIER,
    LocalDataset,
    import_local,
    query_local,
    verify_local,
)
from machinarch.telemetry.profile import (
    MAX_PROFILE_BYTES,
    EquipmentProfile,
    Preset,
    check_json_keys,
    preset_profile,
)
from machinarch.telemetry.synthetic import Scenario

UPLOAD_PATH = "/api/v1/equipment/import"
UPLOAD_TYPE = b"application/octet-stream"
MAX_UPLOAD_CONTROL = MAX_PROFILE_BYTES + 4096
MAX_UPLOAD = ARCHIVE_LIMIT + MAX_UPLOAD_CONTROL + 4
CASE_ROWS = 256
REPORTS = {
    "synthetic": "Synthetic compressor",
    "metropt3": "MetroPT-3",
    "skab": "SKAB v1",
    "fd002": "C-MAPSS FD002",
    "fd004": "C-MAPSS FD004",
}
ReportId = Literal["synthetic", "metropt3", "skab", "fd002", "fd004"]


class LocalAsset(Manifest):
    id: ChannelId
    profile: EquipmentProfile
    rows: int
    first_clock_us: int
    last_clock_us: int
    first_timestamp: str | None
    last_timestamp: str | None
    suggested_end: str | None
    logical_sha256: SHA
    source_sha256: SHA
    origin: str
    attribution: str | None
    quality: dict[str, JsonValue]

    @classmethod
    def from_manifest(cls, item: LocalDataset) -> "LocalAsset":
        return cls(
            id=item.dataset_id,
            profile=item.profile,
            rows=item.rows,
            first_clock_us=item.parts[0].first_clock_us,
            last_clock_us=item.parts[-1].last_clock_us,
            first_timestamp=item.profile.clock.query_text(item.parts[0].first_clock_us),
            last_timestamp=item.profile.clock.query_text(item.parts[-1].last_clock_us),
            suggested_end=item.profile.clock.query_text(
                min(item.parts[-1].last_clock_us + 1, item.parts[0].first_clock_us + 600_000_000)
            ),
            logical_sha256=item.logical_sha256,
            source_sha256=item.source.sha256,
            origin=item.origin,
            attribution=item.attribution,
            quality=item.summary.model_dump(mode="json"),
        )


class LocalAssetPage(Manifest):
    items: list[LocalAsset]
    unavailable: list[str]
    total: int


class Upload(Manifest):
    id: ChannelId
    profile: EquipmentProfile
    format: Literal["csv", "parquet"]
    origin: Annotated[str, Field(min_length=1, max_length=512)]
    attribution: Annotated[str, Field(min_length=1, max_length=512)] | None = None


class ReportLabel(Manifest):
    id: ReportId
    name: str


class Recommendation(Manifest):
    run: Identity
    detector: DetectorId
    observed_days: float
    incidents_per_day: float
    threshold: float


class CaseSample(Manifest):
    position: int
    clock_s: int
    source_timestamp: str
    source_row: int
    measurements: dict[str, float | None]
    quality_codes: dict[str, int]
    regime: str
    flatline_mask: int
    gap: bool
    score: float | None
    threshold: float | None
    score_unavailable_reason: str | None
    attribution: dict[str, float] | None


class CaseContext(Manifest):
    dataset: DatasetKind
    detector: DetectorId
    run: Identity
    onset: int
    end: int
    basis: Literal["reconstructed", "verified_bundle"]
    truncated: bool
    rows: list[CaseSample]


def _prefix(
    loaded: Loaded,
    phase: PartitionName,
    scenario: Scenario | None,
    alarm: Alarm,
    before: int,
    after: int,
    session: Session | None = None,
) -> CaseContext:
    start, end = alarm.start - before, alarm.start + after
    point = session.checkpoints.nearest(0, start) if session else None
    cursor = Cursor(loaded, phase, scenario, state=point.cursor if point else None)
    earlier: deque[CaseSample] = deque(maxlen=CASE_ROWS)
    later: list[CaseSample] = []
    deadline = monotonic() + 180
    truncated = False
    try:
        while (frame := cursor.advance()) is not None:
            if frame.index % 32 == 0 and (
                monotonic() > deadline or (session is not None and session.cancelled.is_set())
            ):
                raise ServiceError("case_context_expired")
            scored = frame.scored
            clock = scored.observation.clock
            if clock < start:
                continue
            if clock > end:
                break
            if clock >= alarm.start and len(later) >= CASE_ROWS:
                truncated = True
                break
            row = CaseSample.model_validate(
                {
                    **{
                        key: value
                        for key, value in telemetry_snapshot(
                            scored, loaded.data.dataset == "metropt3"
                        ).items()
                        if key in CaseSample.model_fields
                    },
                    "position": frame.index,
                    "gap": frame.gap,
                    "score": scored.score,
                    "threshold": loaded.threshold,
                    "score_unavailable_reason": scored.reason,
                    "attribution": dict(
                        zip(attribution_names(loaded.model.kind), scored.attribution, strict=True)
                    )
                    if scored.attribution is not None
                    else None,
                }
            )
            if clock < alarm.start:
                truncated |= len(earlier) == CASE_ROWS
                earlier.append(row)
            else:
                later.append(row)
    finally:
        cursor.close()
    return CaseContext(
        dataset=loaded.data.dataset,
        detector=loaded.model.kind,
        run=loaded.run,
        onset=alarm.start,
        end=alarm.end,
        basis="reconstructed",
        truncated=truncated,
        rows=[*earlier, *later],
    )


def design_router(service: Service, limits: ResourceLimits) -> APIRouter:
    stores = service.registry
    router = APIRouter(prefix="/api/v1")
    read_slot = asyncio.Semaphore(2)
    upload_slot = asyncio.Lock()

    async def read[T](work: Callable[[], T]) -> T:
        if read_slot.locked():
            raise ServiceError("operation_rate_limited", 429)
        async with read_slot:
            job = asyncio.get_running_loop().run_in_executor(service.worker, work)
            try:
                return await asyncio.shield(job)
            except asyncio.CancelledError:
                try:
                    await job
                except Exception:
                    pass
                raise

    @router.get("/equipment/assets")
    async def assets(offset: Annotated[int, Query(ge=0, le=256)] = 0) -> LocalAssetPage:
        def inventory() -> LocalAssetPage:
            folder = registry(stores.data_root / "local")
            entries = list(islice(folder.iterdir(), 257)) if folder.exists() else []
            if len(entries) > 256:
                raise ServiceError("equipment_inventory_capacity", 413)
            entries = sorted(
                (p for p in entries if not p.name.startswith(".")), key=lambda p: p.name
            )
            items, unavailable = [], []
            for path in entries[offset : offset + 8]:
                try:
                    IDENTIFIER.validate_python(path.name)
                    raw = read_manifest(registry(path) / "manifest.json")
                    check_json_keys(raw)
                    manifest = LocalDataset.model_validate_json(raw)
                    if manifest.dataset_id != path.name:
                        raise DatasetError("mismatched local equipment identity")
                    items.append(LocalAsset.from_manifest(manifest))
                except (OSError, ValueError):
                    unavailable.append(path.name)
            return LocalAssetPage(items=items, unavailable=unavailable, total=len(entries))

        return await read(inventory)

    @router.get("/equipment/presets/{preset}")
    async def preset(preset: Preset) -> EquipmentProfile:
        return preset_profile(preset)

    @router.get("/equipment/assets/{identity}")
    async def asset(identity: ChannelId) -> LocalAsset:
        def detail() -> LocalAsset:
            path = registry(stores.data_root / "local" / identity)
            raw = read_manifest(path / "manifest.json")
            check_json_keys(raw)
            manifest = LocalDataset.model_validate_json(raw)
            if manifest.dataset_id != identity:
                raise DatasetError("mismatched local equipment identity")
            return LocalAsset.from_manifest(manifest)

        return await read(detail)

    @router.get("/equipment/assets/{identity}/samples")
    async def local_samples(
        identity: ChannelId,
        start: Annotated[str, Query(max_length=40)],
        end: Annotated[str, Query(max_length=40)],
        limit: Annotated[int, Query(ge=1, le=1000)] = 512,
    ) -> dict[str, object]:
        return {
            "items": await read(
                lambda: list(query_local(stores.data_root, identity, limits, start, end, limit))
            )
        }

    @router.post("/equipment/assets/{identity}/verify")
    async def verify_asset(identity: ChannelId) -> LocalAsset:
        return LocalAsset.from_manifest(
            await read(lambda: verify_local(stores.data_root, identity, limits))
        )

    @router.post("/equipment/import", status_code=201)
    async def upload(request: Request) -> LocalAsset:
        if request.scope.get("raw_path", UPLOAD_PATH.encode()) != UPLOAD_PATH.encode():
            raise ServiceError("not_found", 404)
        if upload_slot.locked():
            raise ServiceError("equipment_import_in_progress", 429)
        async with upload_slot:
            work = registry(stores.work_root)
            work.mkdir(mode=0o700, parents=True, exist_ok=True)
            with TemporaryDirectory(dir=work, prefix=".equipment-upload-") as scratch:
                path = Path(scratch) / "uploaded"
                length = int(request.headers.get("content-length", "0"))
                transfer = 0
                header = bytearray()
                metadata = None
                size = 0
                try:
                    async with asyncio.timeout(120):
                        with path.open("xb") as output:
                            async for chunk in request.stream():
                                transfer += len(chunk)
                                if transfer > length:
                                    raise ServiceError("request_body_too_large", 413)
                                if metadata is None:
                                    header.extend(chunk)
                                    if len(header) < 4:
                                        continue
                                    size = int.from_bytes(header[:4], "big")
                                    if (
                                        not 1 <= size <= MAX_UPLOAD_CONTROL
                                        or not 0 < length - 4 - size <= ARCHIVE_LIMIT
                                    ):
                                        raise ServiceError("invalid_equipment_upload", 422)
                                    if len(header) < 4 + size:
                                        continue
                                    raw = bytes(header[4 : 4 + size])
                                    try:
                                        check_json_keys(raw)
                                        metadata = Upload.model_validate_json(raw)
                                    except ValueError:
                                        raise ServiceError(
                                            "invalid_equipment_profile", 422
                                        ) from None
                                    output.write(header[4 + size :])
                                    header.clear()
                                else:
                                    output.write(chunk)
                except TimeoutError:
                    raise ServiceError("request_body_timeout", 408) from None
                except ClientDisconnect:
                    raise ServiceError("upload_disconnected", 400) from None
                if metadata is None or transfer != length:
                    raise ServiceError("invalid_equipment_upload", 422)
                spec = metadata
                source = path.with_suffix("." + spec.format)
                path.rename(source)
                result = await read(
                    lambda: import_local(
                        stores.data_root,
                        spec.id,
                        source,
                        spec.profile,
                        limits,
                        origin=spec.origin,
                        attribution=spec.attribution,
                    )
                )
                return LocalAsset.from_manifest(result)

    @router.get("/equipment/benchmarks")
    async def benchmark_list() -> list[ReportLabel]:
        root = registry(stores.work_root.parent / "equipment-validation-v1")
        return [
            ReportLabel(id=identity, name=REPORTS[identity])
            for identity in ("synthetic", "metropt3", "skab", "fd002", "fd004")
            if (root / identity / "evaluation" / "report.json").is_file()
        ]

    @router.get("/equipment/benchmarks/{identity}")
    async def benchmark(identity: ReportId) -> Benchmark:
        def verified() -> Benchmark:
            root = registry(stores.work_root.parent / "equipment-validation-v1" / identity)
            raw = read_manifest(registry(root / "evaluation") / "report.json")
            check_json_keys(raw)
            report = Benchmark.model_validate_json(raw)
            layout = Layout(
                EquipmentProfile.model_validate_json(json.dumps(report.fit.profile)),
                external_regimes=REGIMES if identity in ("fd002", "fd004") else (),
            )
            expected = {"skab": "skab-v1", "fd002": "cmapss-fd002", "fd004": "cmapss-fd004"}
            if (
                report.fit.case != expected.get(identity, identity)
                or layout.identity != report.fit.profile_sha256
            ):
                raise DatasetError("equipment report identity mismatch")
            for kind in ALL:
                _, artifact = load(root / kind.value, layout, frozen_protocol())
                row = report.fit.models.get(kind.value)
                if not isinstance(row, dict) or (
                    artifact.detector != kind
                    or artifact.source_sha256 != report.fit.source_sha256
                    or artifact.geometry != report.fit.geometry
                    or artifact.fit_sha256 != report.fit.fit_sha256
                    or artifact.monitor_sha256 != report.fit.monitor_sha256
                    or row.get("calibration") != artifact.calibration
                    or row.get("weights")
                    != (artifact.weights.model_dump(mode="json") if artifact.weights else None)
                ):
                    raise DatasetError("equipment report differs from its model inventory")
            return report

        return await read(verified)

    @router.get("/equipment/recommendation/{dataset}")
    async def recommendation(dataset: DatasetKind) -> Recommendation | None:
        def choose() -> Recommendation | None:
            candidates = []
            for kind in (DetectorId.TCN, DetectorId.PCA):
                run = DEFAULT_RUNS[dataset, kind]
                try:
                    meta = stores.metadata(run)
                    models = meta.get("models")
                    model = models.get(kind.value) if isinstance(models, dict) else None
                    calibration = model.get("calibration") if isinstance(model, dict) else None
                    if meta["dataset"] != dataset or not isinstance(calibration, dict):
                        continue
                    days, rate, threshold = (
                        calibration.get(k)
                        for k in ("observed_days", "validation_incidents_per_day", "threshold")
                    )
                    if (
                        isinstance(days, float)
                        and isinstance(rate, float)
                        and isinstance(threshold, float)
                    ):
                        if days > 0 and rate <= frozen_protocol().alarm.incidents_per_day:
                            candidates.append(
                                Recommendation(
                                    run=run,
                                    detector=kind,
                                    observed_days=days,
                                    incidents_per_day=rate,
                                    threshold=threshold,
                                )
                            )
                except (OSError, ValueError):
                    continue
            return (
                min(candidates, key=lambda x: (x.incidents_per_day, -x.observed_days, x.detector))
                if candidates
                else None
            )

        return await read(choose)

    @router.get("/equipment/event-clocks/{dataset}")
    async def event_clocks(
        dataset: DatasetKind,
        partition: Literal["validation", "test"],
    ) -> dict[str, int]:
        protocol = frozen_protocol()
        annotations = (
            events(protocol, partition)
            if dataset == "synthetic"
            else _real_events(protocol, partition)
        )
        return {event.label: event.start for event in annotations}

    @router.get("/cases/replay/{identity}/{incident}")
    async def replay_context(
        identity: Identity,
        incident: Annotated[int, Field(ge=1)],
        generation: Annotated[int, Query(ge=1)],
        before: Annotated[int, Query(ge=0, le=1800)] = 1800,
        after: Annotated[int, Query(ge=0, le=1800)] = 900,
    ) -> CaseContext:
        session = service.get(identity)
        alarm = session.playback.incidents.get(incident)
        if session.generation != generation or alarm is None:
            raise ServiceError("incident_generation_changed", 409)
        context = await read(
            lambda: _prefix(
                session.loaded,
                session.spec.partition,
                session.spec.scenario,
                alarm,
                before,
                after,
                session,
            )
        )
        if session.generation != generation or session.cancelled.is_set():
            raise ServiceError("incident_generation_changed", 409)
        return context

    @router.get("/cases/saved/{bundle}")
    async def saved_context(
        bundle: Identity,
        before: Annotated[int, Query(ge=0, le=1800)] = 1800,
        after: Annotated[int, Query(ge=0, le=1800)] = 900,
    ) -> CaseContext:
        def reconstruct() -> CaseContext:
            path = registry(stores.work_root / "exports" / bundle)
            ref, _, frames = evidence.verified_frames(path)
            first = frames[0]
            dataset: DatasetKind = "metropt3" if ref.source_clock == "source_local" else "synthetic"
            kind = DetectorId(first.detector)
            if isinstance(ref, evidence.ReplayMetadata):
                config = evidence.Configuration.model_validate(ref.configuration, strict=False)
                try:
                    # Use the original execution device and verify its complete artifact identity.
                    loaded = stores.load(config.dataset, config.run, kind, config.device)
                    if (
                        loaded.run_digest == config.run_manifest
                        and loaded.artifacts == ref.model_hashes
                        and loaded.data.identity == config.dataset_sha256
                        and loaded.threshold == config.threshold
                        and loaded.protocol_hash == ref.protocol_sha256
                    ):
                        return _prefix(
                            loaded,
                            config.partition,
                            config.scenario,
                            Alarm(**ref.incident.model_dump()),
                            before,
                            after,
                        )
                except (OSError, ValueError, RuntimeError):
                    pass
            return CaseContext(
                dataset=dataset,
                detector=kind,
                run=first.model_run,
                onset=ref.incident.start,
                end=ref.incident.end,
                basis="verified_bundle",
                truncated=False,
                rows=[
                    CaseSample.model_validate(item.model_dump(include=set(CaseSample.model_fields)))
                    for item in frames
                    if ref.incident.start <= item.clock_s <= ref.incident.start + after
                ],
            )

        return await read(reconstruct)

    return router
