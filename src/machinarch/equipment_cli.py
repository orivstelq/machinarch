"""Local equipment model fitting, scoring and fixed benchmark commands."""

from enum import StrEnum
from pathlib import Path

import typer

from machinarch.m1_cli import ConfigPath, DataRoot, operation

equipment_app = typer.Typer(
    help="Fit and evaluate detectors for equipment profiles.", rich_markup_mode=None
)


class Evaluation(StrEnum):
    SYNTHETIC = "synthetic"
    METROPT3 = "metropt3"
    SKAB = "skab"
    FD002 = "cmapss-fd002"
    FD004 = "cmapss-fd004"


@equipment_app.command("fit")
def fit_equipment(
    dataset: str,
    split: Path,
    output: Path,
    detector: str = "mad",
    data_dir: DataRoot = Path("data"),
    config: ConfigPath = Path("machinarch.toml"),
) -> None:
    """Fit one model on a local dataset using explicit chronological boundaries."""
    from machinarch.config import load_config
    from machinarch.learning.detectors import DetectorId
    from machinarch.learning.equipment_runs import train_case
    from machinarch.learning.equipment_sources import Split, local_case
    from machinarch.learning.protocol import frozen_protocol
    from machinarch.telemetry.acquire import read_manifest
    from machinarch.telemetry.profile import check_json_keys

    with operation():
        blob = read_manifest(split)
        check_json_keys(blob)
        protocol = frozen_protocol()
        case = local_case(
            data_dir,
            dataset,
            Split.model_validate_json(blob),
            load_config(config).resources,
            protocol,
        )
        report = train_case(case, protocol, output.absolute(), (DetectorId(detector),))
        typer.echo(report.model_dump_json(indent=2))


@equipment_app.command("score")
def score_equipment(
    dataset: str,
    model_dir: Path,
    start: str = typer.Option(..., "--start"),
    end: str = typer.Option(..., "--end"),
    device: str = "cpu",
    data_dir: DataRoot = Path("data"),
    config: ConfigPath = Path("machinarch.toml"),
) -> None:
    """Score a bounded range with fresh causal state and an immutable compatible model."""
    import json
    from dataclasses import asdict
    from typing import Literal, cast

    import torch
    from threadpoolctl import threadpool_limits  # type: ignore[import-untyped]

    from machinarch.config import load_config
    from machinarch.learning.equipment import SECOND, Layout, Series
    from machinarch.learning.equipment_artifact import load
    from machinarch.learning.equipment_sources import equipment_rows
    from machinarch.learning.protocol import frozen_protocol
    from machinarch.neural.model import execution
    from machinarch.streaming.alarms import IncidentMachine
    from machinarch.telemetry.acquire import DatasetError
    from machinarch.telemetry.local import open_local

    with operation():
        limits = load_config(config).resources
        folder, manifest = open_local(data_dir, dataset)
        layout = Layout(manifest.profile)
        first, last = map(manifest.profile.clock.coordinate, (start, end))
        if not 0 < last - first <= 31 * 86400 * SECOND:
            raise DatasetError("equipment scoring requires an increasing range up to 31 days")
        if device not in {"cpu", "mps"}:
            raise DatasetError("device must be cpu or mps")
        protocol = frozen_protocol()
        with (
            execution(cast(Literal["cpu", "mps"], device), 1) as target,
            threadpool_limits(limits=1),
        ):
            if device == "mps":
                torch.use_deterministic_algorithms(True, warn_only=True)
            model, meta = load(model_dir, layout, protocol)
            if model.neural is not None:
                model.neural.to(target)
            elif device != "cpu":
                raise DatasetError("only the equipment TCN supports MPS")
            stream = Series(
                "selected", lambda: equipment_rows(folder, manifest, layout, limits, first, last)
            )
            alarm = IncidentMachine(meta.threshold, protocol.alarm, layout.gap, SECOND)
            for result in model.score(stream, attribution=True):
                row = result.window.row
                updates = alarm.update(row.clock, row.ordinal, result.score)
                typer.echo(
                    json.dumps(
                        {
                            "type": "score",
                            "clock_us": row.clock,
                            "source_row": row.ordinal,
                            "regime": row.regime,
                            "quality": dict(
                                zip(layout.profile.model_inputs, row.quality, strict=True)
                            ),
                            "score": result.score,
                            "reason": result.reason,
                            "threshold": meta.threshold,
                            "signed_residual": dict(
                                zip(layout.profile.model_inputs, result.signed, strict=True)
                            )
                            if result.signed is not None
                            else None,
                            "incident_state": alarm.state,
                            "incidents": [asdict(item) for item in updates],
                        },
                        allow_nan=False,
                    )
                )
            for item in alarm.finish():
                typer.echo(json.dumps({"type": "incident_finalized", "incident": asdict(item)}))


@equipment_app.command("benchmark")
def benchmark_equipment(
    dataset: Evaluation,
    output: Path,
    archive: Path | None = None,
    data_dir: DataRoot = Path("data"),
    config: ConfigPath = Path("machinarch.toml"),
    reuse_fitted: bool = False,
) -> None:
    """Run the fixed equipment experiment locally; report artifacts stay in OUTPUT."""
    from machinarch.config import load_config
    from machinarch.learning.cmapss import cmapss_case
    from machinarch.learning.equipment_runs import benchmark
    from machinarch.learning.equipment_sources import frozen_case, skab_case
    from machinarch.learning.protocol import DatasetKind, frozen_protocol
    from machinarch.telemetry.acquire import DatasetError

    with operation():
        protocol = frozen_protocol()
        if dataset in {Evaluation.FD002, Evaluation.FD004}:
            if archive is None:
                raise DatasetError("C-MAPSS requires the pinned official NASA --archive")
            case = cmapss_case(archive, "fd002" if dataset is Evaluation.FD002 else "fd004")
        elif dataset is Evaluation.SKAB:
            if archive is None:
                raise DatasetError("SKAB requires the pinned publisher Kaggle v1 --archive")
            case = skab_case(archive)
        else:
            if archive is not None:
                raise DatasetError("--archive applies only to SKAB and C-MAPSS")
            name: DatasetKind = "synthetic" if dataset is Evaluation.SYNTHETIC else "metropt3"
            case = frozen_case(name, data_dir, load_config(config).resources, protocol)
        result = benchmark(case, protocol, output.absolute(), reuse_fitted=reuse_fitted)
        report_dir = "evaluation-reuse" if reuse_fitted else "evaluation"
        typer.echo(f"{result.fit.case}: {output / report_dir / 'report.json'}")
