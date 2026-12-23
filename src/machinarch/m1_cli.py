"""Dataset, query, replay and synthetic telemetry commands."""

import json
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import duckdb
import typer

from machinarch.config import DEFAULT_CONFIG, load_config
from machinarch.telemetry.acquire import (
    DATASET,
    DatasetError,
    fetch,
    read_manifest,
    registry,
    verify_raw,
)
from machinarch.telemetry.profile import Preset, preset_profile, read_profile
from machinarch.telemetry.storage import (
    MAX_QUERY_ROWS,
    normalized_dir,
    open_normalized,
    query,
    verify_replay,
)
from machinarch.telemetry.synthetic import RECORD_FAULTS, Fault, Scenario, generate

dataset_app = typer.Typer(
    help="Acquire and inspect local dataset artifacts.", rich_markup_mode=None
)
synthetic_app = typer.Typer(help="Generate labeled synthetic scenarios.", rich_markup_mode=None)
DEFAULT_DATA = Path("data")
DataRoot = Annotated[Path, typer.Option("--data-dir", help="Local dataset registry root.")]
ConfigPath = Annotated[Path, typer.Option("--config", help="Local Machinarch resource settings.")]


class Dataset(StrEnum):
    METROPT3 = DATASET


class DST(StrEnum):
    REJECT = "reject"
    EARLIER = "earlier"
    LATER = "later"


@contextmanager
def operation() -> Iterator[None]:
    try:
        yield
    except (OSError, ValueError, zipfile.BadZipFile, duckdb.Error) as exc:
        typer.echo(f"Dataset operation failed: {exc}", err=True)
        raise typer.Exit(1) from exc


@dataset_app.command("preset")
def equipment_preset(name: Preset) -> None:
    """Print a built-in equipment profile as JSON."""
    typer.echo(preset_profile(name).model_dump_json(indent=2))


@dataset_app.command("validate-profile")
def validate_profile(profile: Path) -> None:
    """Validate and print a local JSON equipment profile."""
    with operation():
        typer.echo(read_profile(profile).model_dump_json(indent=2))


@dataset_app.command("import")
def dataset_import(
    identity: str,
    source: Path,
    profile: Annotated[Path, typer.Option(help="Versioned equipment profile JSON.")],
    origin: Annotated[str, typer.Option(help="Source origin or acquisition reference.")],
    attribution: Annotated[str | None, typer.Option(help="Source attribution and license.")] = None,
    data_dir: DataRoot = DEFAULT_DATA,
    config: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Import local CSV or Parquet into an immutable equipment dataset."""
    from machinarch.telemetry.local import import_local

    with operation():
        manifest = import_local(
            data_dir,
            identity,
            source,
            read_profile(profile),
            load_config(config).resources,
            origin=origin,
            attribution=attribution,
        )
        typer.echo(manifest.model_dump_json(indent=2))


@dataset_app.command("inspect-local")
def dataset_inspect_local(identity: str, data_dir: DataRoot = DEFAULT_DATA) -> None:
    """Inspect the profile, provenance and quality summary of a local import."""
    from machinarch.telemetry.local import open_local

    with operation():
        _, manifest = open_local(data_dir, identity)
        typer.echo(manifest.model_dump_json(indent=2))


@dataset_app.command("verify-local")
def dataset_verify_local(
    identity: str,
    data_dir: DataRoot = DEFAULT_DATA,
    config: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Verify local source bytes, normalized parts and the logical observation digest."""
    from machinarch.telemetry.local import verify_local

    with operation():
        manifest = verify_local(data_dir, identity, load_config(config).resources)
        typer.echo(json.dumps({"rows": manifest.rows, "logical_sha256": manifest.logical_sha256}))


@dataset_app.command("query-local")
def dataset_query_local(
    identity: str,
    start: Annotated[str, typer.Option(help="Inclusive clock in the profile's basis.")],
    end: Annotated[str, typer.Option(help="Exclusive clock in the profile's basis.")],
    limit: Annotated[int, typer.Option(min=1, max=MAX_QUERY_ROWS)] = 100,
    data_dir: DataRoot = DEFAULT_DATA,
    config: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Query bounded local observations with explicit quality flags as JSON Lines."""
    from machinarch.telemetry.local import query_local

    with operation():
        for row in query_local(
            data_dir, identity, load_config(config).resources, start, end, limit
        ):
            typer.echo(json.dumps(row, separators=(",", ":"), allow_nan=False))


@dataset_app.command("fetch")
def dataset_fetch(dataset: Dataset, data_dir: DataRoot = DEFAULT_DATA) -> None:
    """Acquire the official UCI archive or check the local acquisition."""
    with operation():
        typer.echo(fetch(data_dir).model_dump_json(indent=2))


@dataset_app.command("verify")
def dataset_verify(
    dataset: Dataset,
    data_dir: DataRoot = DEFAULT_DATA,
    config: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Verify raw provenance and any published Parquet offline."""
    with operation():
        raw = verify_raw(data_dir)
        result: dict[str, object] = {"raw": raw.model_dump(mode="json")}
        if normalized_dir(data_dir).exists():
            folder, manifest = open_normalized(data_dir)
            if manifest.source != raw.csv:
                raise DatasetError("normalized source differs from the raw manifest")
            rows, digest = verify_replay(folder, manifest, load_config(config).resources)
            result["normalized"] = {"rows": rows, "logical_replay_sha256": digest}
        typer.echo(json.dumps(result, indent=2))


@dataset_app.command("ingest")
def dataset_ingest(
    dataset: Dataset,
    data_dir: DataRoot = DEFAULT_DATA,
    config: ConfigPath = DEFAULT_CONFIG,
    timezone: Annotated[
        str | None, typer.Option(help="Assume this IANA timezone for CSV clocks.")
    ] = None,
    ambiguous: Annotated[
        DST, typer.Option(help="Policy for repeated wall clock times.")
    ] = DST.REJECT,
    ranges: Annotated[
        Path | None, typer.Option(help="JSON physical limits with rationales.")
    ] = None,
    flatline_after: Annotated[int, typer.Option(min=2, max=100_000)] = 60,
    revision: Annotated[
        str | None, typer.Option(help="Full Git SHA to record in the report.")
    ] = None,
) -> None:
    """Normalize and publish the verified CSV offline."""
    from machinarch.telemetry.ingest import ingest, read_options

    with operation():
        options = read_options(ranges, timezone, ambiguous.value, flatline_after, revision)
        report = ingest(data_dir, load_config(config).resources, options)
        typer.echo(report.model_dump_json(indent=2))


@dataset_app.command("inspect")
def dataset_inspect(dataset: Dataset, data_dir: DataRoot = DEFAULT_DATA) -> None:
    """Print the verified ingestion report."""
    with operation():
        folder, _ = open_normalized(data_dir)
        typer.echo(read_manifest(folder / "report.json").decode("utf-8"), nl=False)


@dataset_app.command("list")
def dataset_list(data_dir: DataRoot = DEFAULT_DATA) -> None:
    """List dataset acquisition and publication status."""
    with operation():
        raw = registry(data_dir / DATASET / "raw")
        normalized = normalized_dir(data_dir)
        typer.echo(
            json.dumps(
                [
                    {
                        "dataset": DATASET,
                        "raw_present": (raw / "provenance.json").is_file(),
                        "normalized_present": (normalized / "manifest.json").is_file(),
                    }
                ]
            )
        )


@dataset_app.command("query")
def dataset_query(
    dataset: Dataset,
    start: Annotated[str, typer.Option(help="Inclusive source-clock start.")],
    end: Annotated[str, typer.Option(help="Exclusive source-clock end.")],
    channel: Annotated[
        list[str], typer.Option(help="Canonical channel to return. Repeat as needed.")
    ],
    limit: Annotated[int, typer.Option(min=1, max=MAX_QUERY_ROWS)] = 100,
    data_dir: DataRoot = DEFAULT_DATA,
    config: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Query a bounded time interval and selected channels."""
    with operation():
        folder, manifest = open_normalized(data_dir)
        rows = query(folder, manifest, load_config(config).resources, start, end, channel, limit)
        for row in rows:
            typer.echo(json.dumps(row, separators=(",", ":"), allow_nan=False))


def replay(
    dataset: Dataset,
    data_dir: DataRoot = DEFAULT_DATA,
    config: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Replay ordered batches offline and verify their logical digest."""
    with operation():
        folder, manifest = open_normalized(data_dir)
        rows, digest = verify_replay(folder, manifest, load_config(config).resources)
        typer.echo(json.dumps({"rows": rows, "logical_replay_sha256": digest}))


@synthetic_app.command("generate")
def synthetic_generate(
    fault: Fault = Fault.MISSING,
    seed: Annotated[int, typer.Option(min=0, max=2**32 - 1)] = 1749,
    steps: Annotated[int, typer.Option(min=3, max=4096)] = 64,
    start: Annotated[int, typer.Option(min=0)] = 5,
    length: Annotated[int | None, typer.Option(min=1)] = None,
    channel: Annotated[
        str | None, typer.Option(help="Canonical channel for measurement faults.")
    ] = None,
    amplitude: Annotated[float, typer.Option(help="Amplitude for spike and drift.")] = 5.0,
) -> None:
    """Emit a labeled scenario manifest and bounded JSON Lines observations."""
    with operation():
        if channel is None and fault not in RECORD_FAULTS:
            channel = "comp" if fault is Fault.INVALID_DIGITAL else "oil_temperature"
        scenario = Scenario(
            fault=fault,
            seed=seed,
            steps=steps,
            start=start,
            length=(1 if fault is Fault.SPIKE else 3) if length is None else length,
            channel=channel,
            amplitude=amplitude,
        )
        for item in generate(scenario):
            typer.echo(json.dumps(item, separators=(",", ":"), allow_nan=False))
