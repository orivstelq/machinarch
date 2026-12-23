"""Versioned loopback HTTP transport for the replay service."""

import asyncio
import ipaddress
import json
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal, cast

import torch
from fastapi import FastAPI, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field, field_validator, model_validator
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from threadpoolctl import threadpool_limits  # type: ignore[import-untyped]

from machinarch.config import ResourceLimits
from machinarch.learning.detectors import DetectorId
from machinarch.learning.protocol import DatasetKind
from machinarch.neural.model import execution
from machinarch.neural.protocol import Device
from machinarch.streaming.contract import (
    BenchmarkPage,
    BenchmarkReport,
    DatasetPage,
    EngineInfo,
    EventEnvelope,
    ExportReceipt,
    IncidentPage,
    ModelPage,
    RunMetadata,
    RunPage,
    SessionIndex,
    SessionState,
    TelemetryPage,
)
from machinarch.streaming.controller import Action, OpenSession, Service, ServiceError
from machinarch.streaming.design_api import MAX_UPLOAD, UPLOAD_PATH, UPLOAD_TYPE, design_router
from machinarch.streaming.engine import MAX_REPLAY_ROWS, GapPolicy, PlaybackSpeed
from machinarch.streaming.evidence import export
from machinarch.streaming.intake_api import intake_call, intake_router
from machinarch.streaming.live import Monitor, MonitorRequest, MonitorStatus
from machinarch.streaming.registry import SERVICE_DETECTORS, PartitionName, Registry, RunId
from machinarch.streaming.review import review_router
from machinarch.streaming.workstation import ASSET_PREFIX, PRESENTATION_PREFIX, Workstation
from machinarch.telemetry.acquire import DatasetError, Manifest
from machinarch.telemetry.metropt import CHANNEL_NAMES, CHANNELS
from machinarch.telemetry.storage import open_normalized, query
from machinarch.telemetry.synthetic import Scenario

MAX_BODY = 8 * 1024
MAX_HEADERS = 8 * 1024
MAX_QUERY = 1024
MAX_CONCURRENT = 12
MAX_RESPONSE = 2 * 1024**2
HOST_DEFAULT = "127.0.0.1"
PORT_DEFAULT = 8765
ParamId = Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")]
Offset = Annotated[int, Query(ge=0, le=256)]
Limit = Annotated[int, Query(ge=1, le=32)]


def authority(host: str, port: int) -> str:
    address = ipaddress.ip_address(host)
    if not address.is_loopback or "%" in host or not 1 <= port <= 65535:
        raise DatasetError("a literal loopback host and valid port are required")
    return f"[{host}]:{port}" if address.version == 6 else f"{host}:{port}"


def error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"code": code}}, status, headers={"Cache-Control": "no-store"})


def response(data: object) -> JSONResponse:
    result = JSONResponse(data, headers={"Cache-Control": "no-store"})
    if len(result.body) > MAX_RESPONSE:
        raise ServiceError("response_capacity_exceeded", 413)
    return result


class LocalGuard:
    def __init__(
        self, app: ASGIApp, *, host: str, token: str, workstation: Workstation | None = None
    ) -> None:
        self.workstation = workstation
        self.app, self.host = app, host.encode("ascii")
        self.origin = b"http://" + self.host
        self.token = b"Bearer " + token.encode("ascii")
        self.active = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if self.active >= MAX_CONCURRENT:
            await error("request_capacity_exceeded", 429)(scope, receive, send)
            return
        self.active += 1
        try:
            await self.handle(scope, receive, send)
        finally:
            self.active -= 1

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = scope["headers"]
        if (
            sum(len(key) + len(value) for key, value in headers) > MAX_HEADERS
            or len(scope.get("query_string", b"")) > MAX_QUERY
            or len(scope["path"]) > 256
        ):
            await error("request_limit_exceeded", 413)(scope, receive, send)
            return

        def values(name: bytes) -> list[bytes]:
            return [value for key, value in headers if key == name]

        if values(b"host") != [self.host]:
            await error("invalid_host", 421)(scope, receive, send)
            return
        origins = values(b"origin")
        if origins and origins != [self.origin]:
            await error("invalid_origin", 403)(scope, receive, send)
            return
        path, method = scope["path"], scope["method"]
        public = (
            self.workstation is not None
            and method in ("GET", "HEAD")
            and self.workstation.public(path)
        )
        if (
            self.workstation is not None
            and method in ("GET", "HEAD")
            and (
                (public and scope.get("raw_path", path.encode()) != path.encode())
                or (not public and path.startswith((ASSET_PREFIX, PRESENTATION_PREFIX)))
            )
        ):
            await error("not_found", 404)(scope, receive, send)
            return
        if path != "/healthz" and not public:
            auth = values(b"authorization")
            if len(auth) != 1 or not secrets.compare_digest(auth[0], self.token):
                await error("authentication_required", 401)(scope, receive, send)
                return
        if scope["method"] in ("POST", "PUT", "PATCH", "DELETE"):
            if values(b"x-machinarch-intent") != [b"control"]:
                await error("csrf_intent_required", 403)(scope, receive, send)
                return
        lengths = values(b"content-length")
        uploading = (
            method == "POST"
            and path == UPLOAD_PATH
            and scope.get("raw_path", path.encode()) == path.encode()
        )
        if lengths and (
            len(lengths) != 1
            or not lengths[0].isdigit()
            or len(lengths[0]) > (9 if uploading else 8)
        ):
            await error("invalid_content_length", 400)(scope, receive, send)
            return
        length = int(lengths[0]) if lengths else 0
        if length > (MAX_UPLOAD if uploading else MAX_BODY):
            await error("request_body_too_large", 413)(scope, receive, send)
            return
        if uploading:
            if not length or values(b"transfer-encoding"):
                await error("upload_requires_content_length", 411)(scope, receive, send)
            elif values(b"content-type") != [UPLOAD_TYPE] or values(b"content-encoding"):
                await error("invalid_equipment_upload_type", 415)(scope, receive, send)
            else:
                await self.app(scope, receive, send)
            return
        if public and self.workstation is not None:
            if length or values(b"transfer-encoding"):
                await error("invalid_static_request", 400)(scope, receive, send)
                return
            await self.workstation.serve(path, method)(scope, receive, send)
            return
        if scope["method"] in ("POST", "PUT", "PATCH") or length or values(b"transfer-encoding"):
            try:
                body = await asyncio.wait_for(self.read_body(receive), timeout=3)
            except TimeoutError:
                await error("request_body_timeout", 408)(scope, receive, send)
                return
            except ServiceError as exc:
                await error(exc.code, exc.status)(scope, receive, send)
                return
            if body and values(b"content-type") != [b"application/json"]:
                await error("json_content_type_required", 415)(scope, receive, send)
                return

            if body:

                def unique(items: list[tuple[str, object]]) -> dict[str, object]:
                    result: dict[str, object] = {}
                    for key, value in items:
                        if key in result:
                            raise ValueError("duplicate JSON member")
                        result[key] = value
                    return result

                try:
                    json.loads(body.decode("utf-8"), object_pairs_hook=unique)
                except (ValueError, RecursionError):
                    await error("invalid_request", 422)(scope, receive, send)
                    return

            async def buffered() -> Message:
                nonlocal body
                if body is None:
                    return await receive()
                stored, body = body, None
                return {"type": "http.request", "body": stored, "more_body": False}

            await self.app(scope, buffered, send)
        else:
            await self.app(scope, receive, send)

    @staticmethod
    async def read_body(receive: Receive) -> bytes | None:
        result = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                raise ServiceError("request_disconnected", 400)
            chunk = message.get("body", b"")
            if len(result) + len(chunk) > MAX_BODY:
                raise ServiceError("request_body_too_large", 413)
            result.extend(chunk)
            if not message.get("more_body"):
                return bytes(result)


class Create(Manifest):
    dataset: DatasetKind
    run: RunId | None = None
    detector: Literal["mad", "ewma", "pca", "isolation-forest", "tcn-autoencoder"] | None = None
    partition: PartitionName = "test"
    device: Device = "cpu"
    speed: PlaybackSpeed = "1x"
    gap_policy: GapPolicy = "preserve"
    scenario: Scenario | None = None

    @field_validator("scenario", mode="before")
    @classmethod
    def json_scenario(cls, data: object) -> Scenario | None:
        if data is None:
            return None
        return Scenario.model_validate_json(json.dumps(data, allow_nan=False))


class Control(Manifest):
    action: Action
    position: Annotated[int, Field(ge=0, le=MAX_REPLAY_ROWS)] | None = None
    speed: PlaybackSpeed | None = None
    clock_s: Annotated[int, Field(ge=0, le=253402300799)] | None = None

    @model_validator(mode="after")
    def position_for_seek(self) -> "Control":
        targets = int(self.position is not None) + int(self.clock_s is not None)
        if targets != int(self.action == "seek"):
            raise ValueError("seek requires one position or source clock coordinate")
        return self


def create_app(
    registry: Registry,
    limits: ResourceLimits,
    token: str,
    *,
    host: str = HOST_DEFAULT,
    port: int = PORT_DEFAULT,
    cleanup: Callable[[], None] = lambda: None,
    workstation: Workstation | None = None,
) -> FastAPI:
    expected_host = authority(host, port)
    service = Service(registry)
    monitor = Monitor(registry)
    expensive_lock = asyncio.Lock()
    last_expensive = -float("inf")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        expiry = asyncio.create_task(service.expire())
        with execution("cpu", 1), threadpool_limits(limits=1):
            following = asyncio.create_task(monitor.follow(service.worker))
            try:
                yield
            finally:
                try:
                    cleanup()
                finally:
                    expiry.cancel()
                    following.cancel()
                    try:
                        with suppress(asyncio.CancelledError):
                            await expiry
                        with suppress(asyncio.CancelledError):
                            await following
                    finally:
                        await service.close()

    app = FastAPI(
        title="Machinarch local API",
        version="1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
        lifespan=lifespan,
        redirect_slashes=False,
    )
    app.add_middleware(LocalGuard, host=expected_host, token=token, workstation=workstation)
    app.state.replay = service

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return error(exc.code, exc.status)

    @app.exception_handler(RequestValidationError)
    async def bad_input(_: Request, _exc: RequestValidationError) -> JSONResponse:
        return error("invalid_request", 422)

    @app.exception_handler(HTTPException)
    async def bad_http(_: Request, exc: HTTPException) -> JSONResponse:
        return error("not_found" if exc.status_code == 404 else "http_error", exc.status_code)

    @app.exception_handler(DatasetError)
    @app.exception_handler(OSError)
    @app.exception_handler(ValueError)
    @app.exception_handler(RuntimeError)
    async def local_failure(_: Request, _exc: Exception) -> JSONResponse:
        return error("local_artifact_or_operation_failed", 409)

    async def local[T](work: Callable[[], T]) -> T:
        nonlocal last_expensive
        if expensive_lock.locked() or monotonic() - last_expensive < 0.25:
            raise ServiceError("operation_rate_limited", 429)
        async with expensive_lock:
            last_expensive = monotonic()
            signal = asyncio.get_running_loop()
            task = signal.run_in_executor(service.worker, work)
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                with suppress(Exception):
                    await task
                raise

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def ready() -> dict[str, str]:
        return {"status": "ready"}

    @app.get("/api/v1/info", response_model=EngineInfo)
    async def info() -> JSONResponse:
        return response(
            {
                "api_version": "1.0",
                "version": version("machinarch"),
                "devices": ["cpu", "mps"] if torch.backends.mps.is_available() else ["cpu"],
                "channels": [asdict(channel) for channel in CHANNELS],
            }
        )

    @app.get("/api/v1/datasets", response_model=DatasetPage)
    async def datasets() -> JSONResponse:
        def inventory() -> list[object]:
            items: list[object] = [
                {
                    "id": "synthetic",
                    "available": True,
                    "clock_basis": "synthetic_utc",
                    "classification": "synthetic_industrial_process",
                }
            ]
            try:
                _, normalized = open_normalized(registry.data_root)
            except (OSError, ValueError):
                items.append({"id": "metropt3", "available": False})
            else:
                items.append(
                    {
                        "id": "metropt3",
                        "available": True,
                        "clock_basis": (
                            "source_local" if normalized.timezone is None else "assumed_timezone"
                        ),
                        "sha256": normalized.replay_sha256,
                        "license": "CC BY 4.0",
                        "raw_sha256": normalized.source.sha256,
                        "first_clock_s": normalized.parts[0].first_clock_s,
                        "last_clock_s": normalized.parts[-1].last_clock_s,
                        "rows": normalized.rows,
                    }
                )
            return items

        return response({"items": await local(inventory)})

    @app.get("/api/v1/runs", response_model=RunPage)
    async def runs(offset: Offset = 0, limit: Limit = 16) -> JSONResponse:
        def inventory() -> dict[str, object]:
            ids = registry.run_ids()
            return {
                "items": [registry.describe(x) for x in ids[offset : offset + limit]],
                "total": len(ids),
                "offset": offset,
            }

        return response(await local(inventory))

    @app.get("/api/v1/runs/{identity}", response_model=RunMetadata)
    async def run_metadata(identity: ParamId) -> JSONResponse:
        return response(await local(lambda: registry.metadata(identity)))

    @app.get("/api/v1/models", response_model=ModelPage)
    async def models(offset: Offset = 0, limit: Limit = 16) -> JSONResponse:
        def inventory() -> dict[str, object]:
            ids = registry.run_ids()
            items: list[dict[str, object]] = []
            for identity in ids:
                item = registry.describe(identity)
                kinds = cast(list[str], item["detectors"])
                items.extend(
                    {**item, "detector": kind} for kind in kinds if kind in SERVICE_DETECTORS
                )
            return {"items": items[offset : offset + limit], "total": len(items), "offset": offset}

        return response(await local(inventory))

    @app.get("/api/v1/benchmarks", response_model=BenchmarkPage | BenchmarkReport)
    async def benchmarks(
        run: Annotated[str | None, Query(pattern=r"^[0-9a-f]{32}$")] = None,
        comparison: Annotated[str | None, Query(pattern=r"^[0-9a-f]{32}$")] = None,
        fresh: bool = False,
        offset: Offset = 0,
        limit: Limit = 16,
    ) -> JSONResponse:
        if run is not None and comparison is not None:
            raise ServiceError("select_one_benchmark", 422)
        if run is not None:
            data = await local(lambda: registry.benchmark(run, fresh=fresh))
            return response({"available": data is not None, "report": data})
        if comparison is not None:
            return response(
                {"available": True, "report": await local(lambda: registry.comparison(comparison))}
            )
        ids, comparisons = await local(lambda: (registry.run_ids(), registry.comparison_ids()))
        return response(
            {
                "run_ids": ids[offset : offset + limit],
                "comparison_ids": comparisons[offset : offset + limit],
            }
        )

    @app.get("/api/v1/telemetry", response_model=TelemetryPage)
    async def telemetry(
        start: Annotated[str, Query(min_length=19, max_length=32)],
        end: Annotated[str, Query(min_length=19, max_length=32)],
        channels: Annotated[str, Query(min_length=1, max_length=256)],
        limit: Annotated[int, Query(ge=1, le=256)] = 64,
        after_clock: Annotated[int | None, Query(ge=0, le=253402300799)] = None,
        after_row: Annotated[int | None, Query(ge=1, le=MAX_REPLAY_ROWS)] = None,
    ) -> JSONResponse:
        selected = channels.split(",")
        if len(set(selected)) != len(selected) or not set(selected) <= set(CHANNEL_NAMES):
            raise ServiceError("invalid_channels", 422)

        if (after_clock is None) != (after_row is None):
            raise ServiceError("invalid_telemetry_cursor", 422)
        cursor = (
            (after_clock, after_row) if after_clock is not None and after_row is not None else None
        )

        def read() -> list[dict[str, object]]:
            folder, manifest = open_normalized(registry.data_root)
            return query(folder, manifest, limits, start, end, selected, limit, after=cursor)

        return response({"dataset": "metropt3", "items": await local(read)})

    last_create = -float("inf")

    @app.get("/api/v1/replay/sessions", response_model=SessionIndex)
    async def active_session() -> JSONResponse:
        current = service.session
        return response(
            {"session": current.snapshot() if current and not current.terminal else None}
        )

    @app.post("/api/v1/replay/sessions", status_code=201, response_model=SessionState)
    async def create(body: Create) -> JSONResponse:
        nonlocal last_create
        if monotonic() - last_create < 1:
            raise ServiceError("operation_rate_limited", 429)
        last_create = monotonic()
        spec = OpenSession(
            body.dataset,
            body.run,
            DetectorId(body.detector) if body.detector else None,
            body.partition,
            body.device,
            body.speed,
            body.gap_policy,
            body.scenario,
        )
        session = await service.create(spec)
        return JSONResponse(
            session.snapshot(), status_code=201, headers={"Cache-Control": "no-store"}
        )

    @app.get("/api/v1/replay/sessions/{identity}", response_model=SessionState)
    async def get(identity: ParamId) -> JSONResponse:
        return response(service.get(identity).snapshot())

    @app.post("/api/v1/replay/sessions/{identity}/control", response_model=SessionState)
    async def control(identity: ParamId, body: Control) -> JSONResponse:
        session = service.get(identity)
        await session.control(
            body.action, position=body.position, clock=body.clock_s, speed=body.speed
        )
        return response(session.snapshot())

    @app.delete("/api/v1/replay/sessions/{identity}")
    async def remove(identity: ParamId) -> JSONResponse:
        await service.delete(identity)
        return response({"status": "deleted"})

    @app.get(
        "/api/v1/replay/sessions/{identity}/events",
        responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
        response_class=StreamingResponse,
    )
    async def events(identity: ParamId, request: Request) -> StreamingResponse:
        journal = service.get(identity).journal
        values = request.headers.getlist("last-event-id")
        raw = values[0] if values else None
        if len(values) > 1 or (
            raw is not None and (len(raw) > 12 or not raw.isascii() or not raw.isdigit())
        ):
            raise ServiceError("invalid_event_cursor", 422)
        after = int(raw) if raw is not None else journal.first_cursor
        journal.validate(after)
        return StreamingResponse(
            journal.subscribe(after),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/api/v1/replay/sessions/{identity}/incidents", response_model=IncidentPage)
    async def incidents(identity: ParamId, offset: Offset = 0, limit: Limit = 16) -> JSONResponse:
        session = service.get(identity)
        values = list(session.playback.incidents.values())
        return response(
            {
                "generation": session.generation,
                "total_retained": len(values),
                "items": [asdict(alarm) for alarm in values[offset : offset + limit]],
            }
        )

    @app.post(
        "/api/v1/replay/sessions/{identity}/incidents/{incident_id}/export",
        response_model=ExportReceipt,
    )
    async def export_incident(
        identity: ParamId,
        incident_id: Annotated[int, PathParam(ge=1, le=MAX_REPLAY_ROWS)],
        generation: Annotated[int, Query(ge=1, le=MAX_REPLAY_ROWS)],
    ) -> JSONResponse:
        session = service.get(identity)
        if generation != session.generation:
            raise ServiceError("incident_generation_changed")
        alarm = session.playback.incidents.get(incident_id)
        if alarm is None:
            raise ServiceError("incident_not_found", 404)
        horizon = session.playback.cursor.position
        record = await local(
            lambda: export(registry.work_root, session, alarm, generation, horizon)
        )
        return response({"bundle": record.id, "rows": record.rows, "version": record.version})

    @app.get("/api/v1/intake/monitor", response_model=MonitorStatus | None)
    async def monitor_status() -> JSONResponse:
        current = monitor.status
        return response(current.model_dump(mode="json") if current is not None else None)

    @app.post("/api/v1/intake/monitor")
    async def monitor_attach(body: MonitorRequest) -> MonitorStatus:
        return await local(lambda: intake_call(lambda: monitor.attach(body)))

    @app.delete("/api/v1/intake/monitor", status_code=204)
    async def monitor_detach() -> None:
        await local(lambda: intake_call(monitor.detach))

    app.include_router(intake_router(registry))
    app.include_router(review_router(registry))
    app.include_router(design_router(service, limits))

    schema = app.openapi()
    components = schema["components"]
    components["securitySchemes"] = {"LocalBearer": {"type": "http", "scheme": "bearer"}}
    event_schema = EventEnvelope.model_json_schema(ref_template="#/components/schemas/{model}")
    for name, definition in event_schema.pop("$defs", {}).items():
        components["schemas"].setdefault(name, definition)
    components["schemas"]["EventEnvelope"] = event_schema
    schema["security"] = [{"LocalBearer": []}]
    schema["paths"]["/healthz"]["get"]["security"] = []
    schema["paths"]["/api/v1/replay/sessions/{identity}/events"]["get"]["x-event-envelope"] = {
        "$ref": "#/components/schemas/EventEnvelope"
    }
    return app


def openapi(path: Path, registry: Registry, limits: ResourceLimits) -> None:
    app = create_app(registry, limits, secrets.token_urlsafe(32))
    with path.open("x", encoding="utf-8") as writer:
        json.dump(app.openapi(), writer, indent=2)
        writer.write("\n")
