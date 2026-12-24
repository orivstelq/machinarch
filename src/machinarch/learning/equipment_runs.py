"""Train and freeze models before opening held-out traces."""

from contextlib import closing
from dataclasses import replace
from itertools import islice
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np
from pydantic import JsonValue
from threadpoolctl import threadpool_limits  # type: ignore[import-untyped]

from machinarch.learning.detectors import CLASSICAL, REFERENCES, DetectorId
from machinarch.learning.equipment import (
    BATCH,
    CausalWindows,
    EquipmentModel,
    Window,
    fit_model,
    sample,
)
from machinarch.learning.equipment_artifact import load, save
from machinarch.learning.equipment_metrics import (
    Projection,
    calibrate_cycles,
    evaluate,
    evaluate_cycles,
    project,
    validation_curve,
)
from machinarch.learning.equipment_sources import Case
from machinarch.learning.metrics import calibrate_traces
from machinarch.learning.protocol import Protocol
from machinarch.neural.model import execution
from machinarch.neural.protocol import experiment
from machinarch.telemetry.acquire import (
    DatasetError,
    Manifest,
    read_manifest,
    staging,
    write_manifest,
)
from machinarch.telemetry.ingest import peak_rss

ALL = (*REFERENCES, *CLASSICAL, DetectorId.TCN)


class TrainingReport(Manifest):
    case: str
    source_sha256: str
    profile_sha256: str
    fit_sha256: str
    monitor_sha256: str
    fit_rows_by_regime: dict[str, int]
    monitor_rows_by_regime: dict[str, int]
    profile: dict[str, JsonValue]
    geometry: dict[str, JsonValue]
    models: dict[str, JsonValue]
    sampling_seconds: float
    validation_seconds: float
    peak_rss_bytes: int | None


class Benchmark(Manifest):
    fit: TrainingReport
    scores: dict[str, JsonValue]
    performance: dict[str, JsonValue]
    peak_rss_bytes: int | None


def _latency(model: EquipmentModel, case: Case) -> dict[str, JsonValue]:
    fit_windows: list[Window] = []
    for series in case.fit:
        with closing(CausalWindows(case.layout).read(series)) as candidates:
            fit_windows.extend(
                islice(
                    (
                        x
                        for x in candidates
                        if x.values is not None and x.row.regime in model.samples
                    ),
                    BATCH - len(fit_windows),
                )
            )
        if len(fit_windows) == BATCH:
            break
    windows = tuple(fit_windows)
    if not windows:
        return {"reason": "no supported fit windows"}
    result: dict[str, JsonValue] = {"basis": "eligible fit trace", "batch_rows": len(windows)}
    for group in (windows[:1], windows):
        measured = model.block(group)
        result[f"scored_batch_{len(group)}"] = sum(item.score is not None for item in measured)
        samples = []
        for _ in range(9):
            start = perf_counter()
            model.block(group)
            samples.append((perf_counter() - start) * 1000)
        result[f"median_batch_{len(group)}_ms"] = median(samples)
    return result


def _evaluate(
    case: Case,
    projected: list[Projection],
    threshold: float | None,
    protocol: Protocol,
) -> dict[str, JsonValue]:
    if case.cycle_axis:
        return evaluate_cycles(projected, threshold, case.layout)
    return evaluate(
        projected,
        threshold,
        protocol.alarm,
        case.layout,
        case.conditional,
        protocol.synthetic_vus_max_buffer,
    )


def train_case(
    case: Case, protocol: Protocol, destination: Path, kinds: tuple[DetectorId, ...]
) -> TrainingReport:
    if destination.exists() or destination.is_symlink():
        raise DatasetError("equipment fit directory already exists")
    temporal = experiment(protocol)
    started = perf_counter()
    train = sample(case.layout, case.fit, temporal.fit_windows_per_regime)
    monitor = sample(case.layout, case.monitor, temporal.monitor_windows_per_regime)
    sampled = perf_counter() - started
    if not any(train.counts.values()):
        raise DatasetError("equipment fit block has no eligible windows")
    models = {}
    model_seconds = {}
    with execution("cpu", 1), threadpool_limits(limits=1):
        for kind in kinds:
            start = perf_counter()
            models[kind], trace = fit_model(kind, case.layout, protocol, temporal, train, monitor)
            model_seconds[kind] = (perf_counter() - start, trace)
        started = perf_counter()
        validation = project(case.validation, models, case.layout)
        validation_seconds = perf_counter() - started
        metadata: dict[str, JsonValue] = {}
        with staging(destination) as folder:
            for kind, model in models.items():
                projected = validation[kind]
                if case.cycle_axis:
                    calibration = calibrate_cycles(projected, protocol.quantiles)
                else:
                    calibration = calibrate_traces(
                        tuple(item.timeline for item in projected),
                        protocol.alarm,
                        protocol.quantiles,
                    )
                seconds, trace = model_seconds[kind]
                artifact = save(
                    folder / kind.value,
                    model,
                    case.identity,
                    train.digest,
                    monitor.digest,
                    calibration,
                    case.geometry,
                    trace,
                )
                metadata[kind.value] = {
                    "training_seconds": seconds,
                    "calibration": calibration,
                    "samples": {name: count for name, count in model.samples.items()},
                    "validation": _evaluate(case, projected, artifact.threshold, protocol),
                    "validation_curve": calibration["candidates"]
                    if case.cycle_axis
                    else validation_curve(projected, calibration["candidates"], protocol.alarm),
                    "latency": _latency(model, case),
                    "parameters": trace.parameters if trace is not None else None,
                    "weights": artifact.weights.model_dump(mode="json")
                    if artifact.weights
                    else None,
                }
            report = TrainingReport(
                case=case.name,
                source_sha256=case.identity,
                profile_sha256=case.layout.identity,
                fit_sha256=train.digest,
                monitor_sha256=monitor.digest,
                geometry=case.geometry,
                fit_rows_by_regime=train.counts,
                monitor_rows_by_regime=monitor.counts,
                profile=case.layout.profile.model_dump(mode="json"),
                models=metadata,
                sampling_seconds=sampled,
                validation_seconds=validation_seconds,
                peak_rss_bytes=peak_rss(),
            )
            write_manifest(folder / "fit.json", report)
    return report


def benchmark(
    case: Case,
    protocol: Protocol,
    destination: Path,
    *,
    reuse_fitted: bool = False,
) -> Benchmark:
    report_dir = destination / ("evaluation-reuse" if reuse_fitted else "evaluation")
    if report_dir.exists() or report_dir.is_symlink():
        raise DatasetError("equipment evaluation directory already exists")
    report = (
        TrainingReport.model_validate_json(read_manifest(destination / "fit.json"))
        if reuse_fitted
        else train_case(case, protocol, destination, ALL)
    )
    if (
        report.case != case.name
        or report.source_sha256 != case.identity
        or report.profile_sha256 != case.layout.identity
        or report.geometry != case.geometry
        or set(report.models) != {kind.value for kind in ALL}
    ):
        raise DatasetError("saved equipment fit does not match the planned benchmark")
    scores: dict[str, JsonValue] = {}
    performance: dict[str, JsonValue] = {}
    with execution("cpu", 1), threadpool_limits(limits=1):
        loaded = {kind: load(destination / kind.value, case.layout, protocol) for kind in ALL}
        models = {kind: pair[0] for kind, pair in loaded.items()}
        for kind, (_, artifact) in loaded.items():
            metadata = report.models[kind.value]
            if (
                not isinstance(metadata, dict)
                or artifact.detector != kind
                or artifact.source_sha256 != report.source_sha256
                or artifact.fit_sha256 != report.fit_sha256
                or artifact.monitor_sha256 != report.monitor_sha256
                or artifact.geometry != report.geometry
                or metadata.get("calibration") != artifact.calibration
                or metadata.get("weights")
                != (artifact.weights.model_dump(mode="json") if artifact.weights else None)
            ):
                raise DatasetError("saved equipment model does not match the frozen fit inventory")
        if reuse_fitted:
            # Annotation-side fixes can be applied without fitting, reselecting or recalibrating.
            validation = project(case.validation, models, case.layout)
            for kind, (model, artifact) in loaded.items():
                metadata = report.models[kind.value]
                assert isinstance(metadata, dict)
                projected = validation[kind]
                metadata["validation"] = _evaluate(case, projected, artifact.threshold, protocol)
                if not case.cycle_axis:
                    metadata["validation_curve"] = validation_curve(
                        projected, artifact.calibration["candidates"], protocol.alarm
                    )
                metadata["latency"] = _latency(model, case)
        for name, open_test in case.tests.items():
            series = open_test()
            started = perf_counter()
            projections = project(series, models, case.layout)
            elapsed = perf_counter() - started
            common = [
                np.logical_and.reduce([np.isfinite(trace.timeline.scores) for trace in group])
                for group in zip(*projections.values(), strict=True)
            ]
            performance[name] = {
                "rows": sum(len(mask) for mask in common),
                "common_rows": sum(int(mask.sum()) for mask in common),
                "suite_projection_seconds": elapsed,
            }
            compared: dict[str, JsonValue] = {}
            for kind, traces in projections.items():
                threshold = loaded[kind][1].threshold
                metrics = _evaluate(case, traces, threshold, protocol)
                restricted = [
                    replace(
                        trace,
                        timeline=replace(
                            trace.timeline, scores=np.where(mask, trace.timeline.scores, np.nan)
                        ),
                    )
                    for trace, mask in zip(traces, common, strict=True)
                ]
                compare = _evaluate(case, restricted, threshold, protocol)
                metrics["common_coverage"] = {
                    key: value
                    for key, value in compare.items()
                    if key not in {"engines", "traces", "exclusions", "regimes"}
                }
                compared[kind.value] = metrics
            scores[name] = compared
    result = Benchmark(
        fit=report, scores=scores, performance=performance, peak_rss_bytes=peak_rss()
    )
    with staging(report_dir) as folder:
        write_manifest(folder / "report.json", result)
    return result
