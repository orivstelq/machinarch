"""Classical detector fitting and numeric-only supported inference."""

from dataclasses import dataclass, field
from enum import StrEnum
from math import ceil, log2
from typing import Protocol as Interface
from typing import cast

import numpy as np
from numpy.typing import NDArray
from sklearn.decomposition import PCA  # type: ignore[import-untyped]
from sklearn.ensemble import IsolationForest  # type: ignore[import-untyped]

from machinarch.learning.features import ANALOG, FEATURES, STABLE, Feature, Vector
from machinarch.learning.protocol import Protocol
from machinarch.telemetry.acquire import DatasetError
from machinarch.telemetry.metropt import Regime

Numeric = NDArray[np.float64]
State = dict[str, Numeric]
SCALE_FLOOR = 1e-6
FOREST_ATOL = 1e-12


class DetectorId(StrEnum):
    MAD = "mad"
    EWMA = "ewma"
    PCA = "pca"
    FOREST = "isolation-forest"
    CONSTANT = "constant"
    RANDOM = "seeded-random"
    TCN = "tcn-autoencoder"


CLASSICAL = (DetectorId.MAD, DetectorId.EWMA, DetectorId.PCA, DetectorId.FOREST)
REFERENCES = (DetectorId.CONSTANT, DetectorId.RANDOM)


@dataclass(frozen=True, slots=True)
class Score:
    value: float | None
    reason: str | None = None
    contributions: tuple[float, ...] | None = None


class Detector(Interface):
    """Shared fit, scoring, reset and exported-state contract."""

    kind: DetectorId

    def score(self, feature: Feature, attribution: bool = False) -> Score: ...
    def reset(self) -> None: ...
    def export(self) -> dict[Regime, State]: ...


def _robust(values: Numeric) -> tuple[Numeric, Numeric]:
    center = np.median(values, axis=0)
    deviation = np.median(np.abs(values - center), axis=0)
    scale = np.maximum(np.maximum(1.4826 * deviation, 0.05 * np.std(values, axis=0)), SCALE_FLOOR)
    return center, scale


def _tail(deviations: Numeric) -> Vector:
    # Top-quarter mean balances local sensitivity with a robust coordinate aggregate.
    start = deviations.shape[1] - max(1, ceil(deviations.shape[1] / 4))
    return np.partition(deviations, start, axis=1)[:, start:].mean(axis=1)


def average_path(counts: Numeric) -> Numeric:
    output = np.zeros_like(counts, dtype=np.float64)
    output[counts == 2] = 1.0
    larger = counts > 2
    size = counts[larger]
    output[larger] = 2 * (np.log(size - 1) + np.euler_gamma) - 2 * (size - 1) / size
    return output


@dataclass(frozen=True)
class Tree:
    left: NDArray[np.int64]
    right: NDArray[np.int64]
    feature: NDArray[np.int64]
    threshold: Vector
    path: Vector
    depth: int


def _integer(values: Numeric) -> NDArray[np.int64]:
    if (np.abs(values) > 100_000).any() or not np.equal(values, np.floor(values)).all():
        raise DatasetError("forest indices or counts are not bounded integers")
    return values.astype(np.int64)


def _tree(values: Numeric, sample_count: int, width: int) -> Tree:
    left, right, feature, counts = (_integer(values[:, i]) for i in (0, 1, 2, 4))
    parents = np.zeros(len(values), dtype=np.int64)
    depths = np.zeros(len(values), dtype=np.int64)
    if counts[0] != sample_count or (counts < 1).any() or (counts > sample_count).any():
        raise DatasetError("forest tree has invalid sample counts")
    max_depth = ceil(log2(sample_count))
    for node, (first, last) in enumerate(zip(left, right, strict=True)):
        if first == last == -1:
            if feature[node] != -2:
                raise DatasetError("invalid forest leaf sentinel")
            continue
        if not (
            node < first < len(values)
            and node < last < len(values)
            and first != last
            and 0 <= feature[node] < width
            and counts[first] + counts[last] == counts[node]
        ):
            raise DatasetError("cyclic, invalid, or out-of-range forest children")
        for child in (first, last):
            parents[child] += 1
            depths[child] = depths[node] + 1
    if (parents[1:] != 1).any() or int(depths.max()) > max_depth:
        raise DatasetError("forest tree has shared or disconnected nodes or excessive depth")
    return Tree(
        left,
        right,
        feature,
        values[:, 3],
        depths + average_path(counts.astype(np.float64)),
        int(depths.max()),
    )


def forest_state(state: State, trees: int, samples: int, width: int = len(FEATURES)) -> list[Tree]:
    offsets, nodes = state["offsets"], state["nodes"]
    if offsets.shape != (trees + 1,) or nodes.ndim != 2 or nodes.shape[1] != 5:
        raise DatasetError("unexpected forest array shape")
    if not 1 <= len(nodes) <= trees * (2 * samples - 1):
        raise DatasetError("forest node budget exceeded")
    boundaries = _integer(offsets)
    if boundaries[0] != 0 or boundaries[-1] != len(nodes) or (np.diff(boundaries) <= 0).any():
        raise DatasetError("invalid forest tree offsets")
    return [
        _tree(nodes[a:b], samples, width)
        for a, b in zip(boundaries[:-1], boundaries[1:], strict=True)
    ]


def _forest_scores(x: Numeric, trees: list[Tree], samples: int) -> Vector:
    data = x.astype(np.float32)
    total = np.zeros(len(x), dtype=np.float64)
    indexes = np.arange(len(x))
    for tree in trees:
        node = np.zeros(len(x), dtype=np.int64)
        for _ in range(tree.depth):
            feature = np.maximum(tree.feature[node], 0)
            child = np.where(
                data[indexes, feature] <= tree.threshold[node], tree.left[node], tree.right[node]
            )
            node = np.where(child >= 0, child, node)
        total += tree.path[node]
    normalizer = float(average_path(np.array([samples], dtype=np.float64))[0])
    return np.exp2(-total / (len(trees) * normalizer))


def _random(ordinals: NDArray[np.int64], seed: int) -> Vector:
    # SplitMix64 on the source ordinal makes the reference independent of batch boundaries.
    mixed = ordinals.astype(np.uint64) + np.uint64(seed) + np.uint64(0x9E3779B97F4A7C15)
    mixed = (mixed ^ (mixed >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    mixed = (mixed ^ (mixed >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return ((mixed ^ (mixed >> np.uint64(31))) >> np.uint64(11)).astype(np.float64) / (2.0**53)


@dataclass
class Model:
    kind: DetectorId
    seed: int
    state: dict[Regime, State]
    samples: dict[Regime, int]
    tree_count: int
    max_samples: int
    feature_width: int = len(FEATURES)
    analog_width: int = len(ANALOG)
    forests: dict[Regime, list[Tree]] = field(init=False)

    def __post_init__(self) -> None:
        self.forests = {}
        if self.kind is DetectorId.FOREST:
            self.forests = {
                regime: forest_state(
                    state,
                    self.tree_count,
                    min(self.max_samples, self.samples[regime]),
                    self.feature_width,
                )
                for regime, state in self.state.items()
            }

    def reset(self) -> None:
        """The feature engine owns the finite history. Fitted inference state is immutable."""

    def export(self) -> dict[Regime, State]:
        return self.state

    def batch(
        self,
        regime: Regime,
        values: Numeric,
        residuals: Numeric,
        ordinals: NDArray[np.int64],
    ) -> tuple[Vector | None, Numeric | None]:
        if regime not in self.samples:
            return None, None
        if self.kind is DetectorId.CONSTANT:
            return np.zeros(len(values), dtype=np.float64), None
        if self.kind is DetectorId.RANDOM:
            return _random(ordinals, self.seed), None
        p = self.state[regime]
        if self.kind is DetectorId.FOREST:
            return _forest_scores(
                values, self.forests[regime], min(self.max_samples, self.samples[regime])
            ), None
        x = (values - p["center"]) / p["scale"]
        if self.kind is DetectorId.PCA:
            x = x - p["pca_mean"]
            error = x - (x @ p["components"].T) @ p["components"]
            contributions = error**2
            return contributions.sum(axis=1), contributions
        if self.kind is DetectorId.EWMA:
            level = np.abs(x[:, : self.analog_width])
            innovation = np.abs((residuals - p["innovation_center"]) / p["innovation_scale"])
            contributions = np.maximum(innovation, 0.5 * level)
        else:
            contributions = np.abs(x)
        return _tail(contributions), contributions

    def score(self, feature: Feature, attribution: bool = False) -> Score:
        if feature.values is None or feature.ewma_residual is None:
            return Score(None, feature.reason or "feature_unavailable")
        values, attribution_values = self.batch(
            feature.regime,
            feature.values[None, :],
            feature.ewma_residual[None, :],
            np.array([feature.source_row], dtype=np.int64),
        )
        if values is None:
            return Score(None, "unsupported_regime")
        if not np.isfinite(values[0]):
            return Score(None, "non_finite_score")
        return Score(
            float(values[0]),
            contributions=tuple(map(float, attribution_values[0]))
            if attribution and attribution_values is not None
            else None,
        )


def _fit_forest(values: Numeric, protocol: Protocol, seed: int) -> State:
    native = IsolationForest(
        n_estimators=protocol.forest_trees,
        max_samples=min(protocol.forest_samples, len(values)),
        random_state=seed,
        max_features=1.0,
        bootstrap=False,
        n_jobs=1,
    )
    native.fit(values)
    trees = [
        np.column_stack(
            (
                item.tree_.children_left,
                item.tree_.children_right,
                item.tree_.feature,
                item.tree_.threshold,
                item.tree_.n_node_samples,
            )
        ).astype(np.float64)
        for item in native.estimators_
    ]
    state = {
        "offsets": np.cumsum([0, *(len(item) for item in trees)], dtype=np.float64),
        "nodes": np.concatenate(trees),
    }
    decoded = forest_state(state, protocol.forest_trees, int(native.max_samples_), values.shape[1])
    rng = np.random.default_rng(seed)
    probes = np.concatenate(
        [values[:128], np.zeros((1, values.shape[1])), rng.normal(size=(64, values.shape[1]))]
    )
    np.testing.assert_allclose(
        _forest_scores(probes, decoded, int(native.max_samples_)),
        -native.score_samples(probes),
        rtol=0,
        atol=FOREST_ATOL,
    )
    return state


def fit(
    kind: DetectorId,
    training: dict[Regime, tuple[Numeric, Numeric]],
    protocol: Protocol,
    *,
    feature_width: int = len(FEATURES),
    analog_width: int = len(ANALOG),
    retain_residual_dimension: bool = False,
) -> Model:
    if kind is DetectorId.TCN:
        raise DatasetError("the temporal detector requires sequence training")
    state: dict[Regime, State] = {}
    samples = {}
    for regime_index, regime in enumerate(STABLE):
        if regime not in training:
            continue
        x, residuals = training[regime]
        if len(x) < protocol.minimum_regime_rows:
            continue
        samples[regime] = len(x)
        if kind in REFERENCES:
            continue
        if kind is DetectorId.FOREST:
            state[regime] = _fit_forest(x, protocol, protocol.seed + regime_index)
            continue
        if kind is DetectorId.PCA:
            center, scale = x.mean(axis=0), np.maximum(x.std(axis=0), SCALE_FLOOR)
            pca = PCA(
                n_components=min(
                    protocol.pca_components, len(x), x.shape[1] - retain_residual_dimension
                ),
                svd_solver="full",
            )
            pca.fit((x - center) / scale)
            state[regime] = {
                "center": center,
                "scale": scale,
                "components": cast(Numeric, pca.components_),
                "pca_mean": cast(Numeric, pca.mean_),
            }
        else:
            center, scale = _robust(x)
            state[regime] = {"center": center, "scale": scale}
            if kind is DetectorId.EWMA:
                innovation, innovation_scale = _robust(residuals)
                state[regime].update(
                    innovation_center=innovation, innovation_scale=innovation_scale
                )
    return Model(
        kind,
        protocol.seed,
        state,
        samples,
        protocol.forest_trees,
        protocol.forest_samples,
        feature_width,
        analog_width,
    )
