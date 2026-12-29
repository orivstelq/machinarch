"""Strict validation of non-executable detector artifacts."""

import hashlib
from collections.abc import Mapping
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import Field

from machinarch.learning.detectors import REFERENCES, SCALE_FLOOR, DetectorId, Model, Numeric, State
from machinarch.learning.features import ANALOG, FEATURES, SCHEMA_HASH, STABLE
from machinarch.learning.protocol import PROTOCOL_SHA256, Protocol
from machinarch.telemetry.acquire import (
    MANIFEST_LIMIT,
    DatasetError,
    FileDigest,
    Manifest,
    hash_file,
    read_manifest,
    registry,
    regular_file,
    write_manifest,
)
from machinarch.telemetry.metropt import Regime

MAX_ARRAY_BYTES = 2 * 1024**2
MAX_HEADER = 1024
SHA = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
REQUIRED = {
    DetectorId.MAD: {"center", "scale"},
    DetectorId.EWMA: {"center", "scale", "innovation_center", "innovation_scale"},
    DetectorId.PCA: {"center", "scale", "pca_mean", "components"},
    DetectorId.FOREST: {"offsets", "nodes"},
    DetectorId.CONSTANT: set(),
    DetectorId.RANDOM: set(),
}


class Artifact(Manifest):
    version: Literal[1]
    detector: DetectorId
    feature_schema_sha256: SHA
    training_data_sha256: SHA
    protocol_sha256: SHA
    commit_sha: Commit
    dependencies: dict[str, str]
    seed: int
    sample_counts: dict[str, Annotated[int, Field(ge=2, le=20_000)]]
    tree_count: int
    max_tree_samples: int
    pca_components: int
    files: Annotated[dict[str, FileDigest], Field(max_length=10)]


def dependencies() -> dict[str, str]:
    return {
        name: version(name)
        for name in (
            "machinarch",
            "numpy",
            "polars",
            "duckdb",
            "scikit-learn",
            "scipy",
            "threadpoolctl",
        )
    }


def compatible_dependencies(recorded: dict[str, str], runtime: dict[str, str]) -> bool:
    """Accept earlier formats only with the same numerical dependency versions."""
    if recorded == runtime:
        return True
    pair = (recorded.get("machinarch"), runtime.get("machinarch"))
    if pair not in {
        ("0.1.0", "0.2.0"),
        ("0.1.0", "1.0.0"),
        ("0.2.0", "1.0.0"),
        ("0.1.0", "1.1.0rc1"),
        ("0.2.0", "1.1.0rc1"),
        ("1.0.0", "1.1.0rc1"),
        ("0.1.0", "1.1.0"),
        ("0.2.0", "1.1.0"),
        ("1.0.0", "1.1.0"),
        ("1.1.0rc1", "1.1.0"),
    }:
        return False
    return {**recorded, "machinarch": runtime["machinarch"]} == runtime


def _filename(regime: Regime, key: str) -> str:
    return f"{regime.value}-{key}.npy"


def export(
    path: Path, model: Model, protocol: Protocol, training_hash: str, commit: str
) -> Artifact:
    path.mkdir()
    hashes = {}
    for regime, state in model.export().items():
        for name, values in state.items():
            filename = _filename(regime, name)
            with (path / filename).open("xb") as output:
                np.lib.format.write_array(
                    output, np.asarray(values, dtype="<f8"), version=(1, 0), allow_pickle=False
                )
            hashes[filename] = hash_file(path / filename, MAX_ARRAY_BYTES)
    manifest = Artifact(
        version=1,
        detector=model.kind,
        feature_schema_sha256=SCHEMA_HASH,
        training_data_sha256=training_hash,
        protocol_sha256=PROTOCOL_SHA256,
        commit_sha=commit,
        dependencies=dependencies(),
        seed=model.seed,
        sample_counts={key.value: count for key, count in model.samples.items()},
        tree_count=protocol.forest_trees,
        max_tree_samples=protocol.forest_samples,
        pca_components=protocol.pca_components,
        files=hashes,
    )
    write_manifest(path / "model.json", manifest)
    return manifest


def _read_array(path: Path, expected: FileDigest) -> Numeric:
    if expected.bytes > MAX_ARRAY_BYTES:
        raise DatasetError("model array exceeds the artifact size limit")
    with regular_file(path).open("rb") as source:
        payload = source.read(expected.bytes + 1)
    if len(payload) != expected.bytes or hashlib.sha256(payload).hexdigest() != expected.sha256:
        raise DatasetError(f"artifact digest mismatch: {path.name}")
    with BytesIO(payload) as stream:
        if np.lib.format.read_magic(stream) != (1, 0):
            raise DatasetError("unsupported model array format")
        # Parse the bounded NPY header before requesting any allocation.
        shape, fortran, dtype = np.lib.format.read_array_header_1_0(
            stream, max_header_size=MAX_HEADER
        )
        if (
            dtype.str != "<f8"
            or fortran
            or not 1 <= len(shape) <= 2
            or any(not 0 < axis <= 65_536 for axis in shape)
        ):
            raise DatasetError("invalid model array layout or dtype")
        count = shape[0] if len(shape) == 1 else shape[0] * shape[1]
        if count * 8 != expected.bytes - stream.tell():
            raise DatasetError("model array length disagrees with header")
        offset = stream.tell()
    result = np.frombuffer(payload, dtype="<f8", offset=offset).reshape(shape)
    if not np.isfinite(result).all() or (np.abs(result) > 1e24).any():
        raise DatasetError("unsafe numeric model array")
    return result


def _validate_linear(kind: DetectorId, state: State, n: int, components: int) -> None:
    for key in ("center", "scale"):
        if state[key].shape != (len(FEATURES),):
            raise DatasetError("invalid model normalization shape")
    if (state["scale"] < SCALE_FLOOR).any():
        raise DatasetError("invalid model normalization scale")
    if kind is DetectorId.EWMA:
        if any(
            state[key].shape != (len(ANALOG),) for key in ("innovation_center", "innovation_scale")
        ):
            raise DatasetError("invalid EWMA state shape")
        if (state["innovation_scale"] < SCALE_FLOOR).any():
            raise DatasetError("invalid EWMA normalization scale")
    if kind is DetectorId.PCA:
        vectors = state["components"]
        count = min(n, components, len(FEATURES))
        if (
            state["pca_mean"].shape != (len(FEATURES),)
            or vectors.shape != (count, len(FEATURES))
            or not np.allclose(vectors @ vectors.T, np.eye(count), atol=1e-8, rtol=0)
        ):
            raise DatasetError("invalid PCA projection")


def load(
    path: Path,
    protocol: Protocol,
    *,
    training_hash: str,
    commit: str,
    detector: DetectorId,
    expected_meta: FileDigest | None = None,
) -> Model:
    if detector not in REQUIRED:
        raise DatasetError("unsupported classical artifact detector")
    path = registry(path)
    meta = read_manifest(path / "model.json")
    if expected_meta is not None and (
        len(meta) != expected_meta.bytes or hashlib.sha256(meta).hexdigest() != expected_meta.sha256
    ):
        raise DatasetError("model metadata hash mismatch")
    artifact = Artifact.model_validate_json(meta)
    if (
        artifact.detector != detector
        or artifact.feature_schema_sha256 != SCHEMA_HASH
        or artifact.protocol_sha256 != PROTOCOL_SHA256
        or artifact.training_data_sha256 != training_hash
        or artifact.commit_sha != commit
        or artifact.seed != protocol.seed
        or artifact.tree_count != protocol.forest_trees
        or artifact.max_tree_samples != protocol.forest_samples
        or artifact.pca_components != protocol.pca_components
        or not compatible_dependencies(artifact.dependencies, dependencies())
    ):
        raise DatasetError("model metadata is incompatible with this frozen run")
    if not set(artifact.sample_counts) <= {regime.value for regime in STABLE} or any(
        not protocol.minimum_regime_rows <= n <= protocol.max_training_rows_per_regime
        for n in artifact.sample_counts.values()
    ):
        raise DatasetError("invalid model training support")
    samples = {Regime(regime): n for regime, n in artifact.sample_counts.items()}
    keys = REQUIRED[artifact.detector]
    if set(artifact.files) != {_filename(regime, key) for regime in samples for key in keys}:
        raise DatasetError("unexpected model array inventory")
    arrays: dict[Regime, State] = {}
    if artifact.detector not in REFERENCES:
        for regime, count in samples.items():
            state = {
                key: _read_array(
                    path / _filename(regime, key), artifact.files[_filename(regime, key)]
                )
                for key in keys
            }
            if artifact.detector is not DetectorId.FOREST:
                _validate_linear(artifact.detector, state, count, artifact.pca_components)
            arrays[regime] = state
    return Model(
        artifact.detector,
        artifact.seed,
        arrays,
        samples,
        artifact.tree_count,
        artifact.max_tree_samples,
    )


def fingerprints(path: Path, manifest: Artifact) -> Mapping[str, FileDigest]:
    return {"model.json": hash_file(path / "model.json", MANIFEST_LIMIT), **manifest.files}
