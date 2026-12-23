"""Local serve, replay and incident evidence commands."""

import ipaddress
import json
import os
import secrets
import socket
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from typing import Annotated, cast

import typer
from threadpoolctl import threadpool_limits  # type: ignore[import-untyped]

from machinarch.config import DEFAULT_CONFIG, load_config
from machinarch.learning.detectors import DetectorId
from machinarch.m1_cli import ConfigPath, DataRoot, operation
from machinarch.neural.protocol import Device
from machinarch.telemetry.acquire import DatasetError, read_manifest, registry
from machinarch.telemetry.ingest import peak_rss
from machinarch.telemetry.synthetic import Scenario

incident_app = typer.Typer(help="Verify local incident evidence bundles.")
Runs = Annotated[Path, typer.Option("--runs-dir", help="Accepted experiment registry.")]
Work = Annotated[Path, typer.Option("--work-dir", help="Local diagnostic and evidence storage.")]


class Dataset(StrEnum):
    METRO = "metropt3"
    SYNTHETIC = "synthetic"


class Detector(StrEnum):
    MAD = "mad"
    EWMA = "ewma"
    PCA = "pca"
    FOREST = "isolation-forest"
    TCN = "tcn-autoencoder"


class Speed(StrEnum):
    REAL = "1x"
    FAST = "10x"
    FASTER = "100x"
    UNPACED = "unpaced"


@contextmanager
def credential(directory: Path) -> Iterator[tuple[Path, str, Callable[[], None]]]:
    directory = registry(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = TemporaryDirectory(prefix="session-", dir=directory)
    with temporary as folder:
        path = Path(folder) / "credential"
        token = secrets.token_urlsafe(32)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="ascii") as writer:
            writer.write(token + "\n")
        yield path, token, temporary.cleanup


def serve(
    host: Annotated[str, typer.Option(help="Literal loopback address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(min=1, max=65535)] = 8765,
    api_only: Annotated[
        bool, typer.Option(help="Serve the local API without the workstation.")
    ] = False,
    config: ConfigPath = DEFAULT_CONFIG,
    data_dir: DataRoot = Path("data"),
    runs_dir: Runs = Path("runs"),
    work_dir: Work = Path("artifacts/streaming"),
    schema: Annotated[
        Path | None, typer.Option("--write-openapi", help="Write schema and exit.")
    ] = None,
) -> None:
    """Start the authenticated loopback API in one process."""
    import uvicorn

    from machinarch.streaming.api import authority, create_app, openapi
    from machinarch.streaming.registry import Registry
    from machinarch.streaming.workstation import Workstation

    with operation():
        bind = authority(host, port)
        limits = load_config(config).resources
        sources = Registry(registry(data_dir), registry(runs_dir), registry(work_dir))
        if schema is not None:
            openapi(registry(schema), sources, limits)
            return
        workstation = None if api_only else Workstation.load()
        family = socket.AF_INET6 if ipaddress.ip_address(host).version == 6 else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as listener:
            if os.name == "nt":
                listener.setsockopt(socket.SOL_SOCKET, vars(socket)["SO_EXCLUSIVEADDRUSE"], 1)
            else:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind((host, port))
                listener.listen(16)
            except OSError:
                raise DatasetError(f"cannot bind local API on {bind}") from None
            with credential(sources.work_root / "credentials") as (path, token, cleanup):
                app = create_app(
                    sources,
                    limits,
                    token,
                    host=host,
                    port=port,
                    cleanup=cleanup,
                    workstation=workstation,
                )
                typer.echo(f"Local API http://{bind}")
                if workstation is not None:
                    typer.echo(f"Workstation http://{bind}/operations")
                typer.echo(f"Read the local authorization credential from {path}")
                opts = uvicorn.Config(
                    app,
                    host=host,
                    port=port,
                    workers=1,
                    proxy_headers=False,
                    access_log=False,
                    limit_concurrency=16,
                    backlog=16,
                    timeout_keep_alive=5,
                    timeout_graceful_shutdown=5,
                    http="h11",
                    ws="none",
                    server_header=False,
                    h11_max_incomplete_event_size=8192,
                )
                server = uvicorn.Server(opts)
                server.run(sockets=[listener])
                if not server.started:
                    raise DatasetError("local API startup failed")


def stream(
    dataset: Dataset,
    run: Annotated[str | None, typer.Option("--run", help="An accepted run ID.")] = None,
    detector: Detector | None = None,
    partition: Annotated[
        str, typer.Option(help="Frozen train, validation or test partition.")
    ] = "test",
    device: Annotated[str, typer.Option(help="cpu or explicit mps for the neural model.")] = "cpu",
    speed: Speed = Speed.UNPACED,
    limit: Annotated[int, typer.Option(min=1, max=2_000_000)] = 100,
    compress_gaps: bool = False,
    scenario: Annotated[Path | None, typer.Option(help="M1 synthetic fault scenario JSON.")] = None,
    verify_offline: bool = False,
    profile: bool = False,
    batch_rows: Annotated[int | None, typer.Option(min=1, max=8192)] = None,
    data_dir: DataRoot = Path("data"),
    runs_dir: Runs = Path("runs"),
    work_dir: Work = Path("artifacts/streaming"),
) -> None:
    """Replay a frozen run locally or compare it with accepted offline evidence."""
    from machinarch.neural.model import NeuralModel, execution
    from machinarch.streaming.engine import MAX_REPLAY_SECONDS, Cursor, delay
    from machinarch.streaming.parity import compare
    from machinarch.streaming.registry import PartitionName, Registry

    with operation():
        if partition not in ("train", "validation", "test") or device not in ("cpu", "mps"):
            raise DatasetError("select a frozen partition and compatible execution device")
        if verify_offline and (partition != "test" or scenario is not None):
            raise DatasetError("offline parity requires the original frozen test partition")
        if profile and (verify_offline or speed is not Speed.UNPACED):
            raise DatasetError("profile requires unpaced replay without offline comparison")
        target = cast(Device, device)
        with execution(target, 1), threadpool_limits(limits=1):
            loaded = Registry(data_dir, runs_dir, work_dir).load(
                dataset.value,
                run,
                DetectorId(detector.value) if detector else None,
                target,
            )
            if verify_offline:
                result = compare(loaded, batch_rows)
                typer.echo(json.dumps(result, allow_nan=False))
                if not result["parity"]:
                    raise typer.Exit(1)
                return

            injected = (
                Scenario.model_validate_json(read_manifest(registry(scenario)))
                if scenario
                else None
            )
            cursor = Cursor(loaded, cast(PartitionName, partition), injected, batch_rows)
            started = perf_counter()
            due = started
            try:
                for _ in range(limit):
                    frame = cursor.advance()
                    if frame is None:
                        break
                    due += delay(
                        frame.delta_seconds,
                        speed.value,
                        frame.gap,
                        "compress" if compress_gaps else "preserve",
                    )
                    if max(due, perf_counter()) - started > MAX_REPLAY_SECONDS:
                        raise DatasetError("replay duration budget exhausted")
                    if due > perf_counter():
                        sleep(due - perf_counter())
                    if not profile:
                        row = frame.scored
                        typer.echo(
                            json.dumps(
                                {
                                    "position": frame.index,
                                    "row": row.observation.source_row,
                                    "clock_s": row.observation.clock,
                                    "clock_basis": (
                                        "source_local"
                                        if dataset is Dataset.METRO
                                        else "synthetic_utc"
                                    ),
                                    "regime": row.feature.regime,
                                    "reason": row.reason,
                                    "score": row.score,
                                    "threshold": loaded.threshold,
                                    "gap": frame.gap,
                                    "incident": frame.incident_state,
                                },
                                allow_nan=False,
                            )
                        )
            finally:
                cursor.close()
            if profile:
                elapsed = perf_counter() - started
                metrics: dict[str, object] = {
                    "dataset": dataset.value,
                    "run": loaded.run,
                    "detector": loaded.model.kind,
                    "partition": partition,
                    "rows": cursor.position,
                    "scored": cursor.scored,
                    "unscorable": cursor.unscorable,
                    "inference_failures": cursor.failures,
                    "incidents": cursor.alarm.count,
                    "seconds": elapsed,
                    "rows_per_second": cursor.position / elapsed,
                    "model_and_dataset_init_seconds": loaded.load_seconds,
                    "model_init_seconds": loaded.model_load_seconds,
                    "peak_process_rss_bytes": peak_rss(),
                }
                if isinstance(loaded.model, NeuralModel):
                    metrics["neural_latency_ms"] = loaded.model.latency(loaded.model_load_seconds)
                typer.echo(json.dumps(metrics, allow_nan=False))


@incident_app.command()
def verify(bundle: Path) -> None:
    """Verify a local evidence bundle against its integrity manifest."""
    from machinarch.streaming.evidence import verify as verify_bundle

    with operation():
        value = verify_bundle(bundle)
        typer.echo(
            json.dumps(
                {
                    "id": value.id,
                    "rows": value.rows,
                    "verified": True,
                    "version": value.version,
                    "checks": "replay_interval" if value.version == 2 else "historical_v1",
                }
            )
        )
