"""Machinarch command-line entry points."""

import platform
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer

from machinarch.config import DEFAULT_CONFIG, ConfigError, load_config
from machinarch.equipment_cli import equipment_app
from machinarch.m1_cli import dataset_app, replay, synthetic_app
from machinarch.m2_cli import (
    benchmark_run,
    evaluate_run,
    protocol_app,
    runs_app,
    score_model,
    train_model,
)
from machinarch.m4_cli import incident_app, serve, stream

app = typer.Typer(
    help="Inspect local telemetry, datasets, configuration and runtime.",
    add_completion=False,
    rich_markup_mode=None,
)

app.add_typer(dataset_app, name="dataset")
app.add_typer(equipment_app, name="equipment")
app.add_typer(synthetic_app, name="synthetic")
app.command()(replay)
app.add_typer(protocol_app, name="protocol")
app.add_typer(runs_app, name="runs")
app.command("train")(train_model)
app.command("score")(score_model)
app.command("evaluate")(evaluate_run)
app.command("benchmark")(benchmark_run)
app.command()(serve)
app.command()(stream)
app.add_typer(incident_app, name="incident")

ConfigPath = Annotated[Path, typer.Option("--config", help="Path to a local TOML file.")]


def _show_version(show: bool) -> None:
    if show:
        typer.echo(f"machinarch {version('machinarch')}")
        raise typer.Exit()


@app.callback()
def main(
    version_flag: Annotated[
        bool, typer.Option("--version", callback=_show_version, is_eager=True, help="Show version.")
    ] = False,
) -> None:
    """Machinarch telemetry commands."""


@app.command()
def check_config(config: ConfigPath = DEFAULT_CONFIG) -> None:
    """Validate the configuration file."""
    try:
        settings = load_config(config)
    except ConfigError as exc:
        typer.echo(f"Invalid configuration {ascii(str(config))}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Configuration valid (schema {settings.schema_version}): {ascii(str(config))}")


@app.command()
def doctor(config: ConfigPath = DEFAULT_CONFIG) -> None:
    """Report local runtime and configuration compatibility."""
    implementation = platform.python_implementation()
    compatible = implementation == "CPython" and sys.version_info[:2] == (3, 12)
    typer.echo(f"Python: {implementation} {platform.python_version()}")
    typer.echo(f"Executable: {ascii(sys.executable)}")
    environment = "virtual environment" if sys.prefix != sys.base_prefix else "base environment"
    typer.echo(f"Environment: {environment}")
    typer.echo(f"Platform: {platform.system()} {platform.release()} ({platform.machine()})")
    typer.echo(f"Dependencies: pydantic {version('pydantic')}, typer {version('typer')}")
    status = "compatible" if compatible else "incompatible"
    typer.echo(f"Runtime: {status} (requires CPython 3.12)")
    check_config(config)
    if not compatible:
        raise typer.Exit(code=1)
