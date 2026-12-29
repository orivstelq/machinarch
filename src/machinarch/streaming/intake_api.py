"""Authenticated transport for live telemetry inventory and event-time intake."""

import sqlite3
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Query
from fastapi import Path as PathParam

from machinarch.streaming.controller import ServiceError
from machinarch.streaming.registry import Registry
from machinarch.telemetry.intake import (
    MAX_PAGE,
    Batch,
    DevicePage,
    DeviceProfile,
    DeviceState,
    Flush,
    History,
    Intake,
    IntakeError,
    WriteReceipt,
)

LiveID = Annotated[str, PathParam(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]


def intake_call[T](work: Callable[[], T]) -> T:
    try:
        return work()
    except IntakeError as error:
        raise ServiceError(error.code, error.status) from None
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode in {sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY}:
            raise ServiceError("intake_busy", 503) from None
        raise ServiceError("intake_database_error", 409) from None
    except sqlite3.Error:
        raise ServiceError("intake_database_error", 409) from None


def intake_router(registry: Registry) -> APIRouter:
    router = APIRouter(prefix="/api/v1/intake")

    # The path is present only after first registration. A health check and
    # a list against a new workspace leave its filesystem untouched.
    def store() -> Intake:
        return Intake(registry.work_root)

    @router.get("/devices")
    def devices() -> DevicePage:
        return intake_call(lambda: store().list())

    @router.post("/devices", status_code=201)
    def register(profile: DeviceProfile) -> DeviceState:
        return intake_call(lambda: store().register(profile))

    @router.get("/devices/{identity}/samples")
    def history(
        identity: LiveID,
        after_ms: Annotated[int | None, Query(ge=0, le=4102444800000)] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 48,
        around_ms: Annotated[int | None, Query(ge=946684800000, le=4102444800000)] = None,
    ) -> History:
        """Read the latest page, page forward or keep an event and its successors in view."""
        return intake_call(lambda: store().history(identity, after_ms, limit, around_ms=around_ms))

    @router.post("/devices/{identity}/samples")
    def append(identity: LiveID, batch: Batch) -> WriteReceipt:
        return intake_call(lambda: store().append(identity, batch))

    @router.post("/devices/{identity}/flush")
    def flush(identity: LiveID, request: Flush) -> WriteReceipt:
        return intake_call(lambda: store().flush(identity, request))

    return router
