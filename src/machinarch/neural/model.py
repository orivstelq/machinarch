"""One causal temporal autoencoder and its inference path."""

import random
import time
from collections.abc import Iterator
from contextlib import contextmanager

import numpy as np
import torch
from numpy.typing import NDArray
from torch import Tensor, nn
from torch.nn import functional as F

from machinarch.learning.detectors import DetectorId, Numeric, Score
from machinarch.learning.features import ANALOG, NUMERIC_LIMIT, Feature
from machinarch.neural.protocol import Architecture, Device, DynamicArchitecture, Experiment
from machinarch.telemetry.acquire import DatasetError, Manifest
from machinarch.telemetry.metropt import Regime

Windows = NDArray[np.float32]
CPU_ATOL = 2e-6
CPU_RTOL = 2e-5


class Normalization(Manifest):
    center: tuple[float, ...]
    scale: tuple[float, ...]

    def check(self, experiment: Experiment) -> None:
        if (
            len(self.center) != len(ANALOG)
            or len(self.scale) != len(ANALOG)
            or not np.isfinite((*self.center, *self.scale)).all()
            or max(map(abs, self.center)) > NUMERIC_LIMIT
            or max(self.scale) > 2 * NUMERIC_LIMIT
            or min(self.scale) < experiment.scale_floor
        ):
            raise DatasetError("invalid neural analog normalization")

    def apply(self, values: Windows) -> Windows:
        output = values.copy()
        output[..., : len(ANALOG)] = (
            values[..., : len(ANALOG)] - np.asarray(self.center, dtype=np.float32)
        ) / np.asarray(self.scale, dtype=np.float32)
        return output


def fit_normalization(fit_windows: Windows, experiment: Experiment) -> Normalization:
    analog = fit_windows[..., : len(ANALOG)].astype(np.float64)
    result = Normalization(
        center=tuple(map(float, analog.mean(axis=(0, 1)))),
        scale=tuple(map(float, np.maximum(analog.std(axis=(0, 1)), experiment.scale_floor))),
    )
    result.check(experiment)
    return result


class CausalConv(nn.Module):
    def __init__(self, inputs: int, outputs: int, kernel: int, dilation: int) -> None:
        super().__init__()
        self.left = (kernel - 1) * dilation
        self.conv = nn.Conv1d(inputs, outputs, kernel, dilation=dilation)

    def forward(self, values: Tensor) -> Tensor:
        return self.conv.forward(F.pad(values, (self.left, 0)))


class Autoencoder(nn.Module):
    def __init__(self, arch: Architecture | DynamicArchitecture, batch_limit: int) -> None:
        super().__init__()
        self.arch = type(arch).model_validate(arch.model_dump())
        self.batch_limit = batch_limit
        self.encode1 = CausalConv(arch.inputs, arch.hidden, arch.kernel, arch.dilations[0])
        self.encode2 = CausalConv(arch.hidden, arch.hidden, arch.kernel, arch.dilations[1])
        self.latent = nn.Conv1d(arch.hidden, arch.latent, 1)
        self.decode = CausalConv(arch.latent, arch.hidden, arch.kernel, arch.dilations[2])
        self.output = nn.Conv1d(arch.hidden, arch.outputs, 1)
        if self.parameter_count > arch.parameter_limit:
            raise DatasetError("neural model exceeds parameter limit")

    @property
    def parameter_count(self) -> int:
        return sum(value.numel() for value in self.parameters() if value.requires_grad)

    def forward(self, windows: Tensor) -> Tensor:
        if (
            windows.ndim != 3
            or not 1 <= windows.shape[0] <= self.batch_limit
            or tuple(windows.shape[1:]) != (self.arch.window, self.arch.inputs)
            or windows.dtype != torch.float32
        ):
            raise DatasetError("expected bounded float32 input matching the model shape")
        first = F.relu(self.encode1.forward(windows.transpose(1, 2)))
        encoded = F.relu(self.encode2.forward(first))
        latent = self.latent.forward(encoded)
        decoded = F.relu(self.decode.forward(latent))
        return self.output.forward(decoded).transpose(1, 2)


def select_device(device: Device) -> torch.device:
    if device not in {"cpu", "mps"}:
        raise DatasetError("device must be cpu or explicitly requested mps")
    if device == "mps" and not torch.backends.mps.is_available():
        raise DatasetError("the requested MPS device is unavailable")
    return torch.device(device)


@contextmanager
def execution(device: Device, threads: int, seed: int | None = None) -> Iterator[torch.device]:
    target = select_device(device)
    previous_threads = torch.get_num_threads()
    previous_determinism = torch.are_deterministic_algorithms_enabled()
    previous_warning_only = torch.is_deterministic_algorithms_warn_only_enabled()
    torch.set_num_threads(threads)
    if seed is not None:
        random_state = random.getstate()
        numpy_state = np.random.get_state()
    try:
        torch.use_deterministic_algorithms(device == "cpu")
        if seed is None:
            yield target
        else:
            with torch.random.fork_rng(devices=[]):
                random.seed(seed)
                np.random.seed(seed)
                torch.default_generator.manual_seed(seed)
                if device == "mps":
                    torch.mps.manual_seed(seed)
                yield target
    finally:
        if seed is not None:
            random.setstate(random_state)
            np.random.set_state(numpy_state)
        torch.use_deterministic_algorithms(previous_determinism, warn_only=previous_warning_only)
        torch.set_num_threads(previous_threads)


class NeuralModel:
    kind = DetectorId.TCN

    def __init__(
        self,
        model: Autoencoder,
        normalization: Normalization,
        samples: dict[Regime, int],
        experiment: Experiment,
        device: Device,
    ) -> None:
        self.model = model.eval()
        self.normalization = normalization
        self.samples = samples
        self.protocol = experiment
        self.device = select_device(device)

    def reset(self) -> None:
        """Chronological window state lives in the shared feature engine."""

    def residuals(self, windows: Windows) -> Numeric:
        if (
            windows.ndim != 3
            or not 1 <= len(windows) <= self.protocol.infer_batch
            or windows.shape[1:]
            != (self.protocol.architecture.window, self.protocol.architecture.inputs)
            or windows.dtype != np.float32
            or not np.isfinite(windows).all()
        ):
            raise DatasetError("invalid neural inference windows")
        with torch.inference_mode():
            input_tensor = torch.from_numpy(self.normalization.apply(windows)).to(self.device)
            output = self.model.forward(input_tensor)
            squared = (output[:, -1, :] - input_tensor[:, -1, : len(ANALOG)]).square()
            return squared.cpu().numpy().astype(np.float64)

    def score(self, feature: Feature, attribution: bool = False) -> Score:
        if feature.window is None:
            return Score(None, feature.reason or "window_unavailable")
        if feature.regime not in self.samples:
            return Score(None, "unsupported_regime")
        contributions = self.residuals(np.asarray(feature.window[None], dtype=np.float32))[0]
        result = float(contributions.mean())
        if not np.isfinite(result):
            return Score(None, "non_finite_score")
        return Score(
            result, contributions=tuple(map(float, contributions)) if attribution else None
        )

    def score_windows(
        self,
        batch: tuple[Feature, ...],
        contributions: dict[int, tuple[float, ...]] | None = None,
    ) -> Numeric:
        indexes = [
            i
            for i, item in enumerate(batch)
            if item.window is not None and item.regime in self.samples
        ]
        values = np.full(len(batch), np.nan)
        for offset in range(0, len(indexes), self.protocol.infer_batch):
            selected = indexes[offset : offset + self.protocol.infer_batch]
            windows = np.asarray([batch[i].window for i in selected], dtype=np.float32)
            residuals = self.residuals(windows)
            result = residuals.mean(axis=1)
            if contributions is not None:
                contributions.update(
                    (i, tuple(map(float, values)))
                    for i, values in zip(selected, residuals, strict=True)
                )
            values[selected] = np.where(np.isfinite(result), result, np.nan)
        return values

    def latency(self, cold_load_seconds: float) -> dict[str, float]:
        batch = np.zeros(
            (
                self.protocol.infer_batch,
                self.protocol.architecture.window,
                self.protocol.architecture.inputs,
            ),
            dtype=np.float32,
        )
        before = time.perf_counter()
        self.residuals(batch[:1])
        first = time.perf_counter() - before

        def measure(windows: Windows) -> float:
            times = []
            for _ in range(15):
                start = time.perf_counter()
                self.residuals(windows)
                times.append(time.perf_counter() - start)
            return float(np.median(times) * 1000)

        return {
            "cold_model_load_and_first_inference_ms": (cold_load_seconds + first) * 1000,
            "single_window_median_ms": measure(batch[:1]),
            "full_batch_median_ms": measure(batch),
        }
