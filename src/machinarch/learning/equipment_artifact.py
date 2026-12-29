"""Versioned local equipment model bundles; no pickle or executable state."""

import hashlib
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
import torch
from pydantic import Field, JsonValue
from safetensors.numpy import load as load_arrays
from safetensors.numpy import save_file as save_arrays

from machinarch.learning.artifacts import SHA, compatible_dependencies
from machinarch.learning.detectors import CLASSICAL, REFERENCES, DetectorId, State
from machinarch.learning.equipment import ALGORITHM, BATCH, EquipmentModel, Layout, numeric_model
from machinarch.learning.protocol import PROTOCOL_SHA256, Protocol
from machinarch.neural.artifacts import (
    TensorSpec,
    neural_dependencies,
    tensor_specs,
    validate_tensors,
)
from machinarch.neural.model import Autoencoder
from machinarch.neural.protocol import EXPERIMENT_SHA256, DynamicArchitecture
from machinarch.neural.training import Trace
from machinarch.telemetry.acquire import (
    DatasetError,
    FileDigest,
    Manifest,
    hash_file,
    read_manifest,
    registry,
    regular_file,
    staging,
    write_manifest,
)
from machinarch.telemetry.profile import check_json_keys

WEIGHTS = "weights.safetensors"
MAX_WEIGHTS = 16 * 1024**2


class Artifact(Manifest):
    version: Literal["equipment-causal-v1"] = ALGORITHM
    detector: DetectorId
    profile_sha256: SHA
    source_sha256: SHA
    fit_sha256: SHA
    monitor_sha256: SHA
    protocol_sha256: SHA = PROTOCOL_SHA256
    experiment_sha256: SHA = EXPERIMENT_SHA256
    seed: Literal[1749] = 1749
    samples: Annotated[
        dict[str, Annotated[int, Field(ge=128, le=4000)]], Field(min_length=1, max_length=16)
    ]
    tensors: Annotated[dict[str, TensorSpec], Field(max_length=96)]
    weights: FileDigest | None
    threshold: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None
    calibration: dict[str, JsonValue]
    geometry: dict[str, JsonValue]
    dependencies: dict[str, str]
    training: Trace | None


def _slots(layout: Layout, samples: dict[str, int]) -> dict[str, str]:
    if not samples.keys() <= set(layout.regimes):
        raise DatasetError("equipment artifact contains an unknown regime")
    return {
        regime: f"r{index}." for index, regime in enumerate(layout.regimes) if regime in samples
    }


def save(
    destination: Path,
    model: EquipmentModel,
    source: str,
    fit_digest: str,
    monitor_digest: str,
    calibration: dict[str, JsonValue],
    geometry: dict[str, JsonValue],
    trace: Trace | None,
) -> Artifact:
    slots = _slots(model.layout, model.samples)
    arrays = {
        slots[regime] + key: value
        for regime, state in model.states.items()
        for key, value in state.items()
    }
    if model.neural is not None:
        arrays.update(
            {
                name: value.detach().cpu().numpy()
                for name, value in model.neural.state_dict().items()
            }
        )
    tensors = {
        name: TensorSpec(dtype="F32" if array.dtype == np.float32 else "F64", shape=array.shape)
        for name, array in arrays.items()
    }
    threshold = calibration["threshold"]
    assert threshold is None or isinstance(threshold, float)
    with staging(registry(destination)) as folder:
        weights = None
        if arrays:
            save_arrays(arrays, str(folder / WEIGHTS))
            weights = hash_file(folder / WEIGHTS, MAX_WEIGHTS)
        artifact = Artifact(
            detector=model.kind,
            profile_sha256=model.layout.identity,
            source_sha256=source,
            fit_sha256=fit_digest,
            monitor_sha256=monitor_digest,
            samples=model.samples,
            tensors=tensors,
            weights=weights,
            threshold=threshold,
            calibration=calibration,
            geometry=geometry,
            dependencies=neural_dependencies(),
            training=trace,
        )
        write_manifest(folder / "artifact.json", artifact)
        load(folder, model.layout, model.protocol)
    return artifact


def _shapes(meta: Artifact, layout: Layout, protocol: Protocol) -> dict[str, TensorSpec]:
    width = layout.width
    expected = {}
    if meta.detector is DetectorId.TCN:
        expected.update(tensor_specs(DynamicArchitecture(inputs=width, outputs=width)))
    for regime, prefix in _slots(layout, meta.samples).items():
        shapes: dict[str, tuple[int, ...]] = {}
        if meta.detector is DetectorId.TCN:
            shapes = {
                "center": (width,),
                "scale": (width,),
                "precision": (width, width),
                "ood_center": (width,),
                "ood_limit": (1,),
            }
        elif meta.detector is DetectorId.FOREST:
            entry = meta.tensors.get(prefix + "nodes")
            limit = protocol.forest_trees * (
                2 * min(meta.samples[regime], protocol.forest_samples) - 1
            )
            if entry is None or not 1 <= entry.shape[0] <= limit:
                raise DatasetError("equipment forest node count exceeds bounds")
            shapes = {"nodes": (entry.shape[0], 5), "offsets": (protocol.forest_trees + 1,)}
        elif meta.detector in CLASSICAL:
            shapes = {"center": (2 * width,), "scale": (2 * width,)}
            if meta.detector is DetectorId.PCA:
                components = min(protocol.pca_components, meta.samples[regime], 2 * width - 1)
                shapes.update(components=(components, 2 * width), pca_mean=(2 * width,))
            if meta.detector is DetectorId.EWMA:
                shapes.update(innovation_center=(width,), innovation_scale=(width,))
        expected.update(
            {prefix + key: TensorSpec(dtype="F64", shape=shape) for key, shape in shapes.items()}
        )
    return expected


def load(folder: Path, layout: Layout, protocol: Protocol) -> tuple[EquipmentModel, Artifact]:
    folder = registry(folder)
    blob = read_manifest(folder / "artifact.json")
    check_json_keys(blob)
    meta = Artifact.model_validate_json(blob)
    if (
        meta.profile_sha256 != layout.identity
        or not compatible_dependencies(meta.dependencies, neural_dependencies())
        or meta.protocol_sha256 != PROTOCOL_SHA256
        or meta.experiment_sha256 != EXPERIMENT_SHA256
        or meta.threshold != meta.calibration.get("threshold")
        or (meta.training is None) != (meta.detector is not DetectorId.TCN)
    ):
        raise DatasetError("incompatible equipment artifact or calibration")
    expected = _shapes(meta, layout, protocol)
    if meta.tensors != expected or bool(expected) != (meta.weights is not None):
        raise DatasetError("unexpected equipment tensor inventory")
    arrays = {}
    if meta.weights is not None:
        with regular_file(folder / WEIGHTS).open("rb") as stream:
            payload = stream.read(MAX_WEIGHTS + 1)
        if (
            len(payload) > MAX_WEIGHTS
            or len(payload) != meta.weights.bytes
            or hashlib.sha256(payload).hexdigest() != meta.weights.sha256
        ):
            raise DatasetError("equipment weights failed integrity verification")
        validate_tensors(payload, expected)
        arrays = load_arrays(payload)
        if not all(np.isfinite(value).all() for value in arrays.values()):
            raise DatasetError("non-finite equipment model state")
    states: dict[str, State] = {}
    classical = {}
    neural = None
    for regime, prefix in _slots(layout, meta.samples).items():
        state = {
            key.removeprefix(prefix): array
            for key, array in arrays.items()
            if key.startswith(prefix)
        }
        for key in ("scale", "innovation_scale", "ood_limit"):
            if key in state and (state[key] <= 0).any():
                raise DatasetError("non-positive equipment model scale")
        states[regime] = state
        if meta.detector in (*CLASSICAL, *REFERENCES):
            classical[regime] = numeric_model(
                meta.detector, protocol, layout.width, meta.samples[regime], state
            )
    if meta.detector is DetectorId.TCN:
        arch = DynamicArchitecture(inputs=layout.width, outputs=layout.width)
        # The constructor should not perturb clients' RNGs during a load.
        with torch.random.fork_rng(devices=[]):
            neural = Autoencoder(arch, BATCH)
        neural.load_state_dict(
            {name: torch.from_numpy(arrays[name]) for name in tensor_specs(arch)}
        )
        neural.eval()
    return EquipmentModel(
        layout, meta.detector, protocol, meta.samples, states, classical, neural
    ), meta
