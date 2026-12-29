"""Profile-bound causal features and numeric equipment detectors."""

import hashlib
from collections import deque
from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass
from itertools import batched
from time import perf_counter
from typing import Final, cast

import numpy as np
import torch
from sklearn.covariance import LedoitWolf  # type: ignore[import-untyped]

from machinarch.learning.detectors import DetectorId, Model, Numeric, State, fit
from machinarch.learning.features import NUMERIC_LIMIT, Vector
from machinarch.learning.protocol import Protocol
from machinarch.learning.synthetic import Event
from machinarch.neural.model import Autoencoder, Windows
from machinarch.neural.protocol import DynamicArchitecture, Experiment
from machinarch.neural.training import Trace as TrainingTrace
from machinarch.neural.training import train_windows
from machinarch.telemetry.acquire import DatasetError
from machinarch.telemetry.metropt import Quality, Regime, logical_bytes
from machinarch.telemetry.profile import EquipmentProfile

SECOND = 1_000_000
WINDOW = 12
BATCH = 256
SEED: Final = 1749
ALGORITHM: Final = "equipment-causal-v1"
SLOT = Regime.LOADED  # Model's numeric implementation is used once per named profile regime.


@dataclass(frozen=True, slots=True)
class Reading:
    ordinal: int
    clock: int
    regime: str
    values: tuple[float | None, ...]
    quality: tuple[int, ...]
    regressed: bool = False


@dataclass(frozen=True, slots=True)
class Series:
    identity: str
    read: Callable[[], Iterator[Reading]]
    # Truth is supplied separately and never enters features, fit or calibration.
    events: tuple[Event, ...] | None = None
    eligible_from: int | None = None


class Layout:
    def __init__(
        self, profile: EquipmentProfile, *, external_regimes: tuple[str, ...] = ()
    ) -> None:
        self.profile = profile
        self.names = tuple(item.name for item in profile.signals)
        self.indexes = tuple(self.names.index(name) for name in profile.model_inputs)
        self.cadence = round(profile.cadence_s * SECOND)
        self.gap = profile.gap_limit_us
        self.width = len(self.indexes)
        self.regimes = (
            external_regimes or tuple(rule.name for rule in profile.regimes) or ("normal",)
        )
        self.reset_on_regime_change = not external_regimes
        # The exact profile pins units, ordered inputs, derivations, cadence and rules.
        contract = profile.model_dump_json().encode()
        # Older fits rounded cadence before applying the factor. Bind the new
        # boundary only where that changed eligibility for an integer delta.
        if self.gap != int(self.cadence * profile.gap_factor):
            contract += logical_bytes(("gap_limit_us", self.gap))
        if external_regimes:
            contract += logical_bytes(external_regimes)
        self.identity = hashlib.sha256(contract).hexdigest()

    def reading(
        self,
        ordinal: int,
        clock: int,
        values: tuple[float | None, ...],
        codes: tuple[int, ...],
        regressed: bool = False,
    ) -> Reading:
        if len(values) != len(self.names) or len(codes) != len(self.names):
            raise DatasetError("equipment observation shape differs from its profile")
        if any(
            (value is not None) != (code == Quality.VALID) or not 0 <= code < len(Quality)
            for value, code in zip(values, codes, strict=True)
        ):
            raise DatasetError("equipment observation validity differs from its measurement")
        regime = self.profile.regime(dict(zip(self.names, values, strict=True)))
        return Reading(
            ordinal,
            clock,
            regime,
            tuple(values[i] for i in self.indexes),
            tuple(codes[i] for i in self.indexes),
            regressed,
        )


@dataclass(frozen=True, slots=True)
class Window:
    row: Reading
    values: Numeric | None
    reason: str | None


class CausalWindows:
    """One independent trace; state advances exclusively from observed inputs."""

    def __init__(self, layout: Layout) -> None:
        self.layout = layout
        self.history: deque[tuple[float | None, ...]] = deque(maxlen=WINDOW)
        self.previous: Reading | None = None

    def update(self, row: Reading) -> Window:
        previous, self.previous = self.previous, row
        delta = self.layout.cadence if previous is None else row.clock - previous.clock
        reason = None
        if row.regressed or delta < 0:
            reason = "clock_regression"
        elif not delta:
            reason = "duplicate_clock"
        elif any(code > Quality.MISSING for code in row.quality):
            reason = "invalid_measurement"
        elif Quality.MISSING in row.quality:
            reason = "missing_measurement"
        elif any(
            value is None or not -NUMERIC_LIMIT <= value <= NUMERIC_LIMIT for value in row.values
        ):
            reason = "numerical_domain"
        elif row.regime not in self.layout.regimes:
            reason = "unsupported_regime"
        if reason is not None:
            self.history.clear()
            return Window(row, None, reason)
        if delta > self.layout.gap or (
            self.layout.reset_on_regime_change
            and previous is not None
            and previous.regime != row.regime
        ):
            self.history.clear()
        if len(self.history) == WINDOW:
            values = np.asarray((*tuple(self.history), row.values), dtype=np.float64)
            result = Window(row, values, None)
        else:
            result = Window(row, None, "warmup")
        self.history.append(row.values)
        return result

    def read(self, series: Series) -> Generator[Window]:
        source = iter(series.read())
        try:
            for row in source:
                if series.eligible_from is not None and row.clock < series.eligible_from:
                    yield Window(row, None, "embargo")
                else:
                    yield self.update(row)
        finally:
            if isinstance(source, Generator):
                source.close()


@dataclass(slots=True)
class SampleBank:
    samples: dict[str, Numeric]
    digest: str
    counts: dict[str, int]


def sample(
    layout: Layout, series: Iterable[Series], cap: int, seconds_limit: float = 180
) -> SampleBank:
    # Bound total memory even for 16 regimes and 64 channels.
    cap = min(cap, 8192 // len(layout.regimes))
    buffers = {
        regime: np.empty((cap, WINDOW + 1, layout.width), dtype=np.float64)
        for regime in layout.regimes
    }
    counts = dict.fromkeys(layout.regimes, 0)
    digest = hashlib.sha256()
    deadline = perf_counter() + seconds_limit
    rng = np.random.default_rng(SEED)
    for trace in series:
        digest.update(logical_bytes((trace.identity,)))
        for index, window in enumerate(CausalWindows(layout).read(trace)):
            if index % 256 == 0 and perf_counter() > deadline:
                raise DatasetError("equipment sampling deadline exceeded")
            row = window.row
            digest.update(
                logical_bytes(
                    (row.ordinal, row.clock, row.regime, row.values, row.quality, row.regressed)
                )
            )
            if window.values is None:
                continue
            seen = counts[row.regime]
            slot = seen if seen < cap else int(rng.integers(seen + 1))
            counts[row.regime] += 1
            if slot < cap:
                buffers[row.regime][slot] = window.values
    return SampleBank(
        {regime: block[: min(cap, counts[regime])] for regime, block in buffers.items()},
        digest.hexdigest(),
        counts,
    )


def classical_features(windows: Numeric, alpha: float) -> tuple[Numeric, Numeric]:
    weights = (1 - alpha) ** np.arange(WINDOW - 1, -1, -1, dtype=np.float64)
    weights /= weights.sum()
    current = windows[:, -1]
    return (
        np.concatenate((current, current - windows[:, -2]), axis=1),
        current - np.einsum("w,bwc->bc", weights, windows[:, :-1], optimize=False),
    )


def normalize(windows: Numeric, state: State) -> Windows:
    return ((windows[:, 1:] - state["center"]) / state["scale"]).astype(np.float32)


def distance(current: Numeric, state: State) -> Vector:
    values = (current - state["center"]) / state["scale"] - state["ood_center"]
    return cast(
        Vector, np.einsum("bi,ij,bj->b", values, state["precision"], values, optimize=False)
    )


@dataclass(slots=True)
class Result:
    window: Window
    score: float | None
    reason: str | None
    signed: tuple[float, ...] | None = None


@dataclass(slots=True)
class EquipmentModel:
    layout: Layout
    kind: DetectorId
    protocol: Protocol
    samples: dict[str, int]
    states: dict[str, State]
    classical: dict[str, Model]
    neural: Autoencoder | None

    def block(self, group: tuple[Window, ...], *, attribution: bool = False) -> list[Result]:
        result = [Result(window, None, window.reason or "unfitted_regime") for window in group]
        eligible: dict[str, list[int]] = {}
        for index, item in enumerate(group):
            regime = item.row.regime
            if item.values is not None and regime in self.samples:
                eligible.setdefault(regime, []).append(index)
        for regime, positions in eligible.items():
            values = np.stack([cast(Numeric, group[i].values) for i in positions])
            signed = None
            allowed = np.full(len(values), True)
            if self.neural is not None:
                state = self.states[regime]
                allowed = distance(values[:, -1], state) <= state["ood_limit"][0]
                scores = np.full(len(values), np.nan, dtype=np.float64)
                if allowed.any():
                    device = next(self.neural.parameters()).device
                    data = torch.from_numpy(normalize(values[allowed], state)).to(device)
                    with torch.inference_mode():
                        residual = (data[:, -1, :] - self.neural(data)[:, -1, :]).cpu().numpy()
                    scores[allowed] = (residual.astype(np.float64) ** 2).mean(axis=1)
                    if attribution:
                        signed = np.zeros((len(values), self.layout.width))
                        signed[allowed] = residual * state["scale"]
            else:
                x, residuals = classical_features(values, self.protocol.ewma_alpha)
                classical_scores, _ = self.classical[regime].batch(
                    SLOT,
                    x,
                    residuals,
                    np.array([group[i].row.ordinal for i in positions], dtype=np.int64),
                )
                assert classical_scores is not None
                scores = classical_scores
            for i, index in enumerate(positions):
                score = float(scores[i])
                if not allowed[i]:
                    result[index].reason = "out_of_distribution"
                elif not np.isfinite(score) or (
                    signed is not None and not np.isfinite(signed[i]).all()
                ):
                    result[index].reason = "non_finite_score"
                else:
                    result[index] = Result(
                        group[index],
                        score,
                        None,
                        tuple(map(float, signed[i])) if signed is not None else None,
                    )
        return result

    def score(self, series: Series, *, attribution: bool = False) -> Iterator[Result]:
        for group in batched(CausalWindows(self.layout).read(series), BATCH):
            yield from self.block(group, attribution=attribution)


def numeric_model(
    kind: DetectorId, protocol: Protocol, width: int, size: int, state: State
) -> Model:
    return Model(
        kind,
        protocol.seed,
        {SLOT: state} if state else {},
        {SLOT: size},
        protocol.forest_trees,
        protocol.forest_samples,
        width * 2,
        width,
    )


def fit_model(
    kind: DetectorId,
    layout: Layout,
    protocol: Protocol,
    experiment: Experiment,
    training: SampleBank,
    monitor: SampleBank,
) -> tuple[EquipmentModel, TrainingTrace | None]:
    start = perf_counter()
    counts: dict[str, int] = {}
    states: dict[str, State] = {}
    classical: dict[str, Model] = {}
    train, watch = [], []
    for regime, windows in training.samples.items():
        if len(windows) < protocol.minimum_regime_rows:
            continue
        if kind is DetectorId.TCN:
            other = monitor.samples[regime]
            if len(other) < experiment.minimum_windows_per_regime:
                continue
            current = windows[:, -1]
            state = {
                "center": current.mean(axis=0),
                "scale": np.maximum(current.std(axis=0), experiment.scale_floor),
            }
            covariance = LedoitWolf().fit((current - state["center"]) / state["scale"])
            state["ood_center"] = covariance.location_
            spectrum, vectors = np.linalg.eigh(covariance.covariance_)
            # Bound precision and retain novelty detection along constant directions.
            state["precision"] = (vectors / np.maximum(spectrum, 0.001)) @ vectors.T
            state["ood_limit"] = np.array(
                [max(1.0, 4 * np.quantile(distance(current, state), 0.999))]
            )
            states[regime] = state
            train.append(normalize(windows, state))
            watch.append(normalize(other, state))
        else:
            x, innovation = classical_features(windows, protocol.ewma_alpha)
            model = fit(
                kind,
                {SLOT: (x, innovation)},
                protocol,
                feature_width=layout.width * 2,
                analog_width=layout.width,
                retain_residual_dimension=True,
            )
            classical[regime] = model
            states[regime] = model.state.get(SLOT, {})
        counts[regime] = len(windows)
    if not counts:
        raise DatasetError(f"insufficient independent equipment windows for {kind.value}")
    neural, trace = None, None
    if kind is DetectorId.TCN:
        neural, trace = train_windows(
            np.concatenate(train),
            np.concatenate(watch),
            DynamicArchitecture(inputs=layout.width, outputs=layout.width),
            experiment,
            SEED,
            "cpu",
            start,
            start + experiment.training_seconds_limit,
        )
    return EquipmentModel(layout, kind, protocol, counts, states, classical, neural), trace
