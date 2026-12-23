"""Chronological training-only sampling and bounded AdamW optimization."""

import hashlib
import time
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
import torch
from torch.nn import functional as F

from machinarch.learning.features import STABLE, FeatureEngine
from machinarch.learning.pipeline import Data
from machinarch.learning.protocol import training_cadence
from machinarch.neural.model import Autoencoder, NeuralModel, Windows, execution, fit_normalization
from machinarch.neural.protocol import Architecture, Device, DynamicArchitecture, Experiment, Seed
from machinarch.telemetry.acquire import DatasetError, Manifest
from machinarch.telemetry.metropt import Regime, clock_seconds


class WindowReservoir:
    def __init__(self, size: int, experiment: Experiment, seed: int) -> None:
        shape = (size, experiment.architecture.window, experiment.architecture.inputs)
        self.values: Windows = np.empty(shape, dtype=np.float32)
        self.rng = np.random.default_rng(seed)
        self.seen = 0

    def add(self, window: np.ndarray) -> None:
        index = self.seen if self.seen < len(self.values) else int(self.rng.integers(self.seen + 1))
        self.seen += 1
        if index < len(self.values):
            self.values[index] = window

    def sample(self) -> Windows:
        return self.values[: min(self.seen, len(self.values))]


@dataclass(frozen=True)
class Prepared:
    fit: Windows
    monitor: Windows
    fit_counts: dict[str, int]
    monitor_counts: dict[str, int]
    support: dict[Regime, int]
    fit_sha256: str
    monitor_sha256: str
    cadence: int
    fit_last_clock_s: int
    monitor_first_clock_s: int


class Epoch(Manifest):
    number: int
    training_mse: float
    monitor_mse: float


class Trace(Manifest):
    epochs: list[Epoch]
    selected_epoch: int
    stopping_reason: str
    training_seconds: float
    peak_rss_bytes: int | None
    parameters: int


def _check_deadline(deadline: float) -> None:
    if time.perf_counter() > deadline:
        raise DatasetError("neural training duration limit exceeded")


def prepare(data: Data, protocol: Experiment, seed: Seed, deadline: float) -> Prepared:
    cut = clock_seconds(
        protocol.metropt3_monitor_start
        if data.dataset == "metropt3"
        else protocol.synthetic_monitor_start
    )
    monitor_start = cut + protocol.internal_embargo_seconds
    lower, upper = data.protocol.split(data.dataset).bounds("train")
    if not lower < cut < monitor_start < upper:
        raise DatasetError("training-internal boundaries must be in the training partition")

    def fit_clocks() -> Iterator[int]:
        for index, item in enumerate(data.partition("train")):
            if index % 256 == 0:
                _check_deadline(deadline)
            if item.clock < cut:
                yield item.clock

    cadence = training_cadence(fit_clocks(), data.protocol)
    if (
        protocol.architecture.window * int(cadence * data.protocol.gap_factor)
        > protocol.internal_embargo_seconds
    ):
        raise DatasetError("training cadence exceeds the frozen internal embargo")
    fit = {
        regime: WindowReservoir(protocol.fit_windows_per_regime, protocol, seed + index)
        for index, regime in enumerate(STABLE)
    }
    monitor = {
        regime: WindowReservoir(protocol.monitor_windows_per_regime, protocol, seed + 100 + index)
        for index, regime in enumerate(STABLE)
    }
    engine = FeatureEngine(
        protocol.architecture.window,
        cadence,
        data.protocol.gap_factor,
        data.protocol.ewma_alpha,
        data.protocol.flatline_after,
        temporal=True,
    )
    train_hash, monitor_hash = hashlib.sha256(), hashlib.sha256()
    last_fit = first_monitor = None
    for index, item in enumerate(data.partition("train")):
        if index % 256 == 0:
            _check_deadline(deadline)
        if item.clock < cut:
            last_fit = item.clock
            train_hash.update(item.logical())
            pool = fit
        elif item.clock >= monitor_start:
            if first_monitor is None:
                first_monitor = item.clock
                engine.reset()
            monitor_hash.update(item.logical())
            pool = monitor
        else:
            continue
        row = engine.update(item)
        if row.window is not None:
            pool[row.regime].add(row.window)

    supported = [
        regime
        for regime in STABLE
        if min(len(fit[regime].sample()), len(monitor[regime].sample()))
        >= protocol.minimum_windows_per_regime
    ]
    if not supported or last_fit is None or first_monitor is None:
        raise DatasetError("insufficient eligible fit and monitor windows for supported regimes")
    return Prepared(
        fit=np.concatenate([fit[regime].sample() for regime in supported]),
        monitor=np.concatenate([monitor[regime].sample() for regime in supported]),
        fit_counts={regime.value: len(fit[regime].sample()) for regime in supported},
        monitor_counts={regime.value: len(monitor[regime].sample()) for regime in supported},
        support={regime: len(fit[regime].sample()) for regime in supported},
        fit_sha256=train_hash.hexdigest(),
        monitor_sha256=monitor_hash.hexdigest(),
        cadence=cadence,
        fit_last_clock_s=last_fit,
        monitor_first_clock_s=first_monitor,
    )


def loss(model: Autoencoder, batch: torch.Tensor) -> torch.Tensor:
    reconstruction = model.forward(batch)[:, -1, :]
    error = F.mse_loss(reconstruction, batch[:, -1, : model.arch.outputs])
    if not bool(torch.isfinite(error).item()):
        raise DatasetError("non-finite neural loss")
    return error


def clip_gradients(model: Autoencoder, cap: float) -> None:
    try:
        torch.nn.utils.clip_grad_norm_(model.parameters(), cap, error_if_nonfinite=True)
    except RuntimeError as exc:
        raise DatasetError("neural gradients could not be clipped to a finite norm") from exc


def fit_model(
    data: Data, protocol: Experiment, seed: Seed, device: Device
) -> tuple[NeuralModel, Prepared, Trace]:
    start = time.perf_counter()
    deadline = start + protocol.training_seconds_limit
    if seed not in protocol.training_seeds:
        raise DatasetError("unsupported neural seed")
    prepared = prepare(data, protocol, seed, deadline)
    normalization = fit_normalization(prepared.fit, protocol)
    fit = normalization.apply(prepared.fit)
    monitor = normalization.apply(prepared.monitor)
    model, trace = train_windows(
        fit, monitor, protocol.architecture, protocol, seed, device, start, deadline
    )
    return NeuralModel(model, normalization, prepared.support, protocol, device), prepared, trace


def train_windows(
    fit: Windows,
    monitor: Windows,
    architecture: Architecture | DynamicArchitecture,
    protocol: Experiment,
    seed: Seed,
    device: Device,
    start: float,
    deadline: float,
) -> tuple[Autoencoder, Trace]:
    from machinarch.telemetry.ingest import peak_rss

    with execution(device, protocol.threads, seed) as target:
        model = Autoencoder(architecture, protocol.infer_batch).to(target)
        optimizer = torch.optim.AdamW(
            model.parameters(), lr=protocol.learning_rate, weight_decay=protocol.weight_decay
        )
        shuffled = np.random.default_rng(seed)
        epochs = []
        best_loss = progress_loss = float("inf")
        best = None
        chosen = stale = 0
        stopping = "epoch_limit"
        for epoch in range(1, protocol.max_epochs + 1):
            order = shuffled.permutation(len(fit))
            model.train()
            total = 0.0
            for offset in range(0, len(order), protocol.train_batch):
                _check_deadline(deadline)
                batch = torch.from_numpy(fit[order[offset : offset + protocol.train_batch]]).to(
                    target
                )
                optimizer.zero_grad(set_to_none=True)
                mse = loss(model, batch)
                torch.autograd.backward(mse)
                clip_gradients(model, protocol.gradient_norm_cap)
                optimizer.step()
                total += float(mse.item()) * len(batch)
            model.eval()
            monitor_total = 0.0
            with torch.inference_mode():
                for offset in range(0, len(monitor), protocol.infer_batch):
                    _check_deadline(deadline)
                    batch = torch.from_numpy(monitor[offset : offset + protocol.infer_batch]).to(
                        target
                    )
                    monitor_total += float(loss(model, batch).item()) * len(batch)
            average = monitor_total / len(monitor)
            epochs.append(Epoch(number=epoch, training_mse=total / len(fit), monitor_mse=average))
            if average < best_loss:
                best_loss = average
                best = {
                    name: tensor.detach().cpu().clone()
                    for name, tensor in model.state_dict().items()
                }
                chosen = epoch
            if progress_loss - average > protocol.minimum_improvement:
                progress_loss, stale = average, 0
            else:
                stale += 1
            if stale >= protocol.patience:
                stopping = "holdout_patience"
                break
        if best is None:
            raise DatasetError("no finite neural checkpoint")
        model.load_state_dict(best, strict=True)
        _check_deadline(deadline)
    trace = Trace(
        epochs=epochs,
        selected_epoch=chosen,
        stopping_reason=stopping,
        training_seconds=time.perf_counter() - start,
        peak_rss_bytes=peak_rss(),
        parameters=model.parameter_count,
    )
    return model.eval(), trace
