"""M3 experiment contract and fresh holdout identity."""

import hashlib
from collections.abc import Iterator
from importlib.resources import files
from typing import Annotated, Literal

from pydantic import Field, model_validator

from machinarch.learning.features import Observation
from machinarch.learning.pipeline import Data
from machinarch.learning.protocol import PROTOCOL_SHA256, Partition, Protocol
from machinarch.learning.synthetic import observations
from machinarch.telemetry.acquire import DatasetError, Manifest

EXPERIMENT_SHA256 = "ba6ac1895a19a244e184ee2841b341a888092de9f57e3c0cc617b4a7efb81c3d"
Device = Literal["cpu", "mps"]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Seed = Literal[1749, 3253, 8123]


class Architecture(Manifest):
    id: Literal["causal-tcn-v1"]
    window: Literal[12]
    inputs: Literal[9]
    hidden: Literal[12]
    latent: Literal[4]
    outputs: Literal[7]
    kernel: Literal[3]
    dilations: tuple[Literal[1], Literal[2], Literal[1]]
    parameter_limit: Literal[200000]


class DynamicArchitecture(Manifest):
    inputs: Annotated[int, Field(ge=1, le=64)]
    outputs: Annotated[int, Field(ge=1, le=64)]
    window: Literal[12] = 12
    hidden: Literal[24] = 24
    latent: Literal[8] = 8
    kernel: Literal[3] = 3
    dilations: tuple[Literal[1], Literal[2], Literal[1]] = (1, 2, 1)
    parameter_limit: Literal[200000] = 200000

    @model_validator(mode="after")
    def matching_channels(self) -> "DynamicArchitecture":
        if self.inputs != self.outputs:
            raise ValueError("equipment TCN reconstructs all configured inputs")
        return self


class Holdout(Manifest):
    id: Literal["synthetic-process-v1-seed-91027"]
    seed: Literal[91027]
    steps: Literal[4800]
    events: tuple[tuple[int, int], ...]
    generator: Literal["unchanged_m2_process_v1"]
    reuses_train_validation: Literal[True]


class Experiment(Manifest):
    version: Literal[1]
    id: Literal["machinarch-tcn-v1"]
    classical_protocol_sha256: Literal[
        "af4b8e4c6a47597e1ac6efade9e625292ee0e657c514048539fc542dcd60e5fb"
    ]
    architecture: Architecture
    input_order: tuple[str, ...]
    normalization: Literal["pooled_fit_reservoir_analog_population_standardization"]
    scale_floor: Positive
    conditioning: Literal["physical_valve_bits_shared_model_supported_current_regimes_only"]
    window_sampling: Literal["chronological_stream_seeded_uniform_reservoir_per_regime"]
    fit_windows_per_regime: Annotated[int, Field(ge=1, le=12000)]
    monitor_windows_per_regime: Annotated[int, Field(ge=1, le=12000)]
    minimum_windows_per_regime: Annotated[int, Field(ge=1, le=12000)]
    metropt3_monitor_start: str
    synthetic_monitor_start: str
    internal_embargo_seconds: Annotated[int, Field(ge=180, le=3600)]
    optimizer: Literal["AdamW"]
    learning_rate: Positive
    weight_decay: Positive
    train_batch: Annotated[int, Field(ge=1, le=128)]
    infer_batch: Annotated[int, Field(ge=1, le=256)]
    max_epochs: Annotated[int, Field(ge=1, le=8)]
    patience: Annotated[int, Field(ge=1, le=8)]
    minimum_improvement: Positive
    gradient_norm_cap: Positive
    training_seconds_limit: Annotated[int, Field(ge=1, le=180)]
    threads: Literal[1]
    artifact_bytes_limit: Literal[1048576]
    training_seeds: tuple[Literal[1749], Literal[3253], Literal[8123]]
    primary_seed: Literal[1749]
    selection: Literal["lowest_internal_holdout_mse_first_epoch_on_tie"]
    alarm_policy: Literal["inherit_classical_v1_without_test_recalibration"]
    metrics: tuple[str, ...]
    fresh_holdout: Holdout

    @model_validator(mode="after")
    def consistent(self) -> "Experiment":
        if (
            self.fit_windows_per_regime + self.monitor_windows_per_regime > 12000
            or self.minimum_windows_per_regime
            > min(self.fit_windows_per_regime, self.monitor_windows_per_regime)
            or len(self.input_order) != self.architecture.inputs
        ):
            raise ValueError("neural sampling or tensor dimensions are outside the protocol")
        return self


def experiment(base: Protocol) -> Experiment:
    payload = files("machinarch.neural").joinpath("experiment-v1.json").read_bytes()
    if hashlib.sha256(payload).hexdigest() != EXPERIMENT_SHA256:
        raise DatasetError("the frozen neural experiment has changed")
    result = Experiment.model_validate_json(payload)
    if (
        result.classical_protocol_sha256 != PROTOCOL_SHA256
        or result.architecture.window != base.window_rows
        or result.fresh_holdout.steps != base.synthetic_steps
        or result.fresh_holdout.events != base.synthetic_events
        or result.fresh_holdout.seed in base.synthetic_seeds
    ):
        raise DatasetError(
            "neural or fresh holdout settings disagree with the frozen classical protocol"
        )
    return result


class FreshData(Data):
    """A new held-out identity sharing only the M2 train and validation definitions."""

    def __init__(self, original: Data, frozen: Experiment) -> None:
        if original.dataset != "synthetic":
            raise DatasetError("the fresh holdout is synthetic")
        super().__init__("synthetic", original.protocol, original.limits)
        self.holdout = frozen.fresh_holdout

    @property
    def identity(self) -> str:
        return hashlib.sha256(f"{EXPERIMENT_SHA256}:{self.holdout.id}".encode()).hexdigest()

    def partition(self, phase: Partition) -> Iterator[Observation]:
        yield from observations(
            self.protocol, phase, test_seed=self.holdout.seed if phase == "test" else None
        )
