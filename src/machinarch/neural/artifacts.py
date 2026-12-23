"""Strict JSON and bounded Safetensors for the fixed neural architecture."""

import hashlib
import json
import struct
from importlib.metadata import version
from math import prod
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import Field
from safetensors import SafetensorError
from safetensors.torch import load as read_tensors
from safetensors.torch import save_file

from machinarch.learning.artifacts import SHA, Commit, compatible_dependencies, dependencies
from machinarch.neural.model import Autoencoder, NeuralModel, Normalization, select_device
from machinarch.neural.protocol import (
    EXPERIMENT_SHA256,
    Architecture,
    Device,
    DynamicArchitecture,
    Experiment,
    Seed,
)
from machinarch.neural.training import Prepared
from machinarch.telemetry.acquire import (
    DatasetError,
    FileDigest,
    Manifest,
    hash_file,
    read_manifest,
    registry,
    regular_file,
    write_manifest,
)
from machinarch.telemetry.metropt import Regime, logical_bytes

WEIGHTS = "weights.safetensors"
HEADER_MAX = 8192


class TensorSpec(Manifest):
    dtype: Literal["F32", "F64"]
    shape: Annotated[tuple[int, ...], Field(min_length=1, max_length=3)]


class NeuralArtifact(Manifest):
    format_version: Literal[1] = 1
    architecture: Architecture
    tensors: Annotated[dict[str, TensorSpec], Field(max_length=16)]
    feature_schema_sha256: SHA
    classical_protocol_sha256: SHA
    experiment_sha256: SHA
    normalization: Normalization
    dataset_sha256: SHA
    fit_data_sha256: SHA
    monitor_data_sha256: SHA
    seed: Seed
    device: Device
    dependencies: dict[str, str]
    commit_sha: Commit
    supported_regimes: dict[str, Annotated[int, Field(gt=0, le=12000)]]
    weights: FileDigest


def neural_dependencies() -> dict[str, str]:
    return {**dependencies(), "torch": version("torch"), "safetensors": version("safetensors")}


def _feature_hash(frozen: Experiment) -> str:
    return hashlib.sha256(
        logical_bytes((frozen.architecture.window, frozen.input_order))
    ).hexdigest()


def tensor_specs(arch: Architecture | DynamicArchitecture) -> dict[str, TensorSpec]:
    layers = (
        ("encode1.conv", arch.hidden, arch.inputs, arch.kernel),
        ("encode2.conv", arch.hidden, arch.hidden, arch.kernel),
        ("latent", arch.latent, arch.hidden, 1),
        ("decode.conv", arch.hidden, arch.latent, arch.kernel),
        ("output", arch.outputs, arch.hidden, 1),
    )
    return {
        f"{name}.{part}": TensorSpec(dtype="F32", shape=shape)
        for name, out, inputs, kernel in layers
        for part, shape in (("weight", (out, inputs, kernel)), ("bias", (out,)))
    }


def save(
    folder: Path,
    model: NeuralModel,
    frozen: Experiment,
    prepared: Prepared,
    dataset_hash: str,
    seed: Seed,
    device: Device,
    commit: str,
) -> NeuralArtifact:
    folder.mkdir()
    weights = folder / WEIGHTS
    save_file(
        {
            key: tensor.detach().cpu().contiguous()
            for key, tensor in model.model.state_dict().items()
        },
        str(weights),
    )
    metadata = NeuralArtifact(
        architecture=frozen.architecture,
        tensors=tensor_specs(frozen.architecture),
        feature_schema_sha256=_feature_hash(frozen),
        classical_protocol_sha256=frozen.classical_protocol_sha256,
        experiment_sha256=EXPERIMENT_SHA256,
        normalization=model.normalization,
        dataset_sha256=dataset_hash,
        fit_data_sha256=prepared.fit_sha256,
        monitor_data_sha256=prepared.monitor_sha256,
        seed=seed,
        device=device,
        dependencies=neural_dependencies(),
        commit_sha=commit,
        supported_regimes={key.value: n for key, n in model.samples.items()},
        weights=hash_file(weights, frozen.artifact_bytes_limit),
    )
    write_manifest(folder / "artifact.json", metadata)
    return metadata


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    output: dict[str, object] = {}
    for key, value in pairs:
        if key in output:
            raise DatasetError("duplicate Safetensors header field")
        output[key] = value
    return output


def validate_tensors(payload: bytes, expected: dict[str, TensorSpec]) -> None:
    if len(payload) < 8:
        raise DatasetError("truncated Safetensors file")
    size = struct.unpack_from("<Q", payload)[0]
    if not 2 <= size <= HEADER_MAX or 8 + size >= len(payload):
        raise DatasetError("Safetensors header exceeds bounds")
    try:
        header = json.loads(payload[8 : 8 + size], object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise DatasetError("invalid Safetensors header") from exc
    if not isinstance(header, dict) or set(header) != set(expected):
        raise DatasetError("Safetensors names differ from the supported architecture")
    offsets = []
    for key, spec in expected.items():
        item = header[key]
        if (
            not isinstance(item, dict)
            or item.keys() != {"dtype", "shape", "data_offsets"}
            or item["dtype"] != spec.dtype
            or item["shape"] != list(spec.shape)
            or not all(type(axis) is int for axis in item["shape"])
        ):
            raise DatasetError(f"invalid Safetensors tensor dtype or shape: {key}")
        bounds = item["data_offsets"]
        if (
            not isinstance(bounds, list)
            or len(bounds) != 2
            or not all(type(value) is int for value in bounds)
        ):
            raise DatasetError("invalid Safetensors offsets")
        start, stop = bounds
        width = 4 if spec.dtype == "F32" else 8
        if not 0 <= start < stop <= len(payload) - 8 - size or stop - start != width * prod(
            spec.shape
        ):
            raise DatasetError("Safetensors byte count does not match declared tensor")
        values = np.frombuffer(
            payload, dtype=f"<f{width}", count=prod(spec.shape), offset=8 + size + start
        )
        if not np.isfinite(values).all():
            raise DatasetError("unexpected trailing bytes or non-finite Safetensors state")
        offsets.append((start, stop))
    end = 0
    for start, stop in sorted(offsets):
        if start != end:
            raise DatasetError("overlapping or non-contiguous Safetensors tensors")
        end = stop
    if end + 8 + size != len(payload):
        raise DatasetError("unexpected trailing bytes or non-finite Safetensors state")


def load(
    folder: Path,
    frozen: Experiment,
    *,
    expected_meta: FileDigest,
    dataset: str,
    fit_digest: str,
    monitor_digest: str,
    seed: Seed,
    device: Device,
    commit: str,
) -> NeuralModel:
    folder = registry(folder)
    blob = read_manifest(folder / "artifact.json")
    if len(blob) != expected_meta.bytes or hashlib.sha256(blob).hexdigest() != expected_meta.sha256:
        raise DatasetError("neural metadata integrity mismatch")
    metadata = NeuralArtifact.model_validate_json(blob)
    expected = tensor_specs(frozen.architecture)
    if (
        metadata.experiment_sha256 != EXPERIMENT_SHA256
        or metadata.classical_protocol_sha256 != frozen.classical_protocol_sha256
        or metadata.architecture != frozen.architecture
        or metadata.tensors != expected
        or metadata.feature_schema_sha256 != _feature_hash(frozen)
        or metadata.dataset_sha256 != dataset
        or metadata.fit_data_sha256 != fit_digest
        or metadata.monitor_data_sha256 != monitor_digest
        or metadata.seed != seed
        or metadata.device != device
        or metadata.commit_sha != commit
        or not compatible_dependencies(metadata.dependencies, neural_dependencies())
        or not metadata.supported_regimes
        or not metadata.supported_regimes.keys() <= {"loaded", "off_or_offloaded"}
        or not all(
            frozen.minimum_windows_per_regime <= n <= frozen.fit_windows_per_regime
            for n in metadata.supported_regimes.values()
        )
    ):
        raise DatasetError("neural metadata disagrees with the frozen run")
    metadata.normalization.check(frozen)
    limit = frozen.artifact_bytes_limit
    if metadata.weights.bytes > limit:
        raise DatasetError("neural weights exceed the artifact size limit")
    with regular_file(folder / WEIGHTS).open("rb") as source:
        weights = source.read(limit + 1)
    if (
        len(weights) != metadata.weights.bytes
        or hashlib.sha256(weights).hexdigest() != metadata.weights.sha256
    ):
        raise DatasetError("neural weight integrity mismatch")
    validate_tensors(weights, expected)
    try:
        state = read_tensors(weights)
    except SafetensorError as exc:
        raise DatasetError("Safetensors rejected the validated payload") from exc
    model = Autoencoder(frozen.architecture, frozen.infer_batch)
    model.load_state_dict(state, strict=True)
    model.to(select_device(device))
    return NeuralModel(
        model,
        metadata.normalization,
        {Regime(key): n for key, n in metadata.supported_regimes.items()},
        frozen,
        device,
    )
