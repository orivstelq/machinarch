"""Durable intake for bounded UTC telemetry from an authenticated local collector."""

import json
import os
import sqlite3
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import time
from typing import Annotated, Literal, cast

from pydantic import Field, model_validator

from machinarch.telemetry.acquire import Manifest, registry
from machinarch.telemetry.metropt import CHANNELS

if sys.platform == "win32":
    from machinarch.telemetry.intake_windows import open_header, private_directory
else:

    def open_header(name: str, flags: int) -> int:
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    def private_directory(path: Path) -> bool:
        return not (path.stat().st_mode & 0o077)


MAX_DEVICES = 32
MAX_RECORDS = 100_000
MAX_PENDING = 512
MAX_PAGE = 128
_APPLICATION = 0x4D41434C
_VERSION = 1
_CHANNELS = {channel.name: channel for channel in CHANNELS}
_SCHEMA = (
    """
    CREATE TABLE device (
        id TEXT PRIMARY KEY, profile TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
        high_ms INTEGER, watermark_ms INTEGER, last_ms INTEGER,
        state TEXT NOT NULL DEFAULT '{}',
        total INTEGER NOT NULL DEFAULT 0, finalized INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE observation (
        device TEXT NOT NULL REFERENCES device(id),
        event_id TEXT NOT NULL, event_ms INTEGER NOT NULL, payload TEXT NOT NULL,
        quality TEXT, gap_ms INTEGER,
        PRIMARY KEY (device, event_id), UNIQUE (device, event_ms)
    ) WITHOUT ROWID
    """,
)


class IntakeError(ValueError):
    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


DeviceID = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
EventID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
EventMS = Annotated[int, Field(ge=946684800000, le=4102444800000)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
Revision = Annotated[int, Field(ge=0, le=2 * MAX_RECORDS)]


class Signal(Manifest):
    unit: Annotated[str, Field(min_length=1, max_length=8)]
    minimum: Finite | None = None
    maximum: Finite | None = None

    @model_validator(mode="after")
    def check(self) -> "Signal":
        if (self.minimum is None) != (self.maximum is None) or (
            self.minimum is not None and self.maximum is not None and self.minimum > self.maximum
        ):
            raise ValueError("configure both bounds in increasing order")
        return self


class DeviceProfile(Manifest):
    id: DeviceID
    source: Literal["synthetic", "collector"]
    cadence_ms: Annotated[int, Field(ge=100, le=3_600_000)]
    lateness_ms: Annotated[int, Field(ge=0, le=3_600_000)] = 5000
    flatline_after: Annotated[int, Field(ge=2, le=4096)] = 10
    signals: Annotated[dict[str, Signal], Field(min_length=1, max_length=15)]

    @model_validator(mode="after")
    def supported(self) -> "DeviceProfile":
        for name, setup in self.signals.items():
            channel = _CHANNELS.get(name)
            if (
                channel is None
                or setup.unit != channel.unit
                or (channel.kind == "digital" and setup.minimum is not None)
            ):
                raise ValueError(
                    "use registered channels and units, with bounds on analog channels"
                )
        return self


class Sample(Manifest):
    event_id: EventID
    event_ms: EventMS
    values: Annotated[dict[str, Finite | None], Field(max_length=15)]


class Batch(Manifest):
    items: Annotated[list[Sample], Field(min_length=1, max_length=16)]


class Flush(Manifest):
    expected_revision: Revision


class Quality(Manifest):
    value: Finite | None
    status: Literal["valid", "missing", "invalid_digital", "out_of_range"]
    flatline: bool


class Observation(Manifest):
    event_id: EventID
    event_ms: EventMS
    readings: dict[str, Quality]
    gap_ms: int | None


class DeviceState(Manifest):
    profile: DeviceProfile
    revision: Revision
    high_ms: EventMS | None
    watermark_ms: int | None
    last_ms: EventMS | None
    pending: int
    finalized: int


class DevicePage(Manifest):
    items: list[DeviceState]


class WriteReceipt(Manifest):
    revision: Revision
    accepted: int
    repeated: int
    finalized: int
    watermark_ms: int | None


class History(Manifest):
    device: DeviceState
    items: list[Observation]


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _check_file(path: Path) -> None:
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
        raise IntakeError("unsafe_intake_file")
    if sys.platform == "win32" and entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise IntakeError("unsafe_intake_file")


class Intake:
    def __init__(self, root: Path) -> None:
        self.path = registry(root / "intake") / "samples.sqlite3"

    @contextmanager
    def connect(self, *, write: bool) -> Iterator[sqlite3.Connection | None]:
        directory = registry(self.path.parent)
        if write:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if (write or (sys.platform == "win32" and self.path.exists())) and not private_directory(
            directory
        ):
            raise IntakeError("unsafe_intake_directory")
        _check_file(self.path)
        for suffix in ("-wal", "-shm", "-journal"):
            _check_file(self.path.with_name(self.path.name + suffix))
        if write:
            try:
                fd = os.open(self.path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        elif not self.path.exists():
            yield None
            return
        mode = "rw" if write else "ro"
        with open(self.path, "rb", opener=open_header) as header:
            if header.read(20)[18:20] == b"\x02\x02":
                raise IntakeError("unsupported_intake_journal")
        connection = sqlite3.connect(
            self.path.as_uri() + f"?mode={mode}", uri=True, timeout=1.0, autocommit=True
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            (app_id,) = connection.execute("PRAGMA application_id").fetchone()
            (version,) = connection.execute("PRAGMA user_version").fetchone()
            if (
                (app_id, version) == (0, 0)
                and write
                and not connection.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            ):
                for statement in _SCHEMA:
                    connection.execute(statement)
                connection.execute(f"PRAGMA application_id={_APPLICATION}")
                connection.execute(f"PRAGMA user_version={_VERSION}")
            elif (app_id, version) != (_APPLICATION, _VERSION):
                raise IntakeError("foreign_intake_database")
            (journal_mode,) = connection.execute("PRAGMA journal_mode").fetchone()
            if journal_mode != "delete":
                raise IntakeError("unsupported_intake_journal")
            yield connection
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    @staticmethod
    def _row(connection: sqlite3.Connection, device: str) -> sqlite3.Row:
        row = connection.execute("SELECT * FROM device WHERE id=?", (device,)).fetchone()
        if row is None:
            raise IntakeError("device_not_found", 404)
        return cast(sqlite3.Row, row)

    @staticmethod
    def _view(row: sqlite3.Row) -> DeviceState:
        count, sealed = row["total"], row["finalized"]
        return DeviceState(
            profile=DeviceProfile.model_validate_json(row["profile"]),
            revision=row["revision"],
            high_ms=row["high_ms"],
            watermark_ms=row["watermark_ms"],
            last_ms=row["last_ms"],
            pending=count - sealed,
            finalized=sealed,
        )

    def register(self, profile: DeviceProfile) -> DeviceState:
        payload = _json(profile.model_dump())
        with self.connect(write=True) as connection:
            assert connection is not None
            row = connection.execute("SELECT * FROM device WHERE id=?", (profile.id,)).fetchone()
            if row is not None:
                if row["profile"] != payload:
                    raise IntakeError("device_profile_conflict")
                return self._view(row)
            (count,) = connection.execute("SELECT count(*) FROM device").fetchone()
            if count >= MAX_DEVICES:
                raise IntakeError("device_capacity", 507)
            connection.execute(
                "INSERT INTO device (id,profile) VALUES (?,?)", (profile.id, payload)
            )
            return self._view(self._row(connection, profile.id))

    def list(self) -> DevicePage:
        with self.connect(write=False) as connection:
            if connection is None:
                return DevicePage(items=[])
            rows = connection.execute("SELECT * FROM device ORDER BY id LIMIT ?", (MAX_DEVICES,))
            return DevicePage(items=[self._view(row) for row in rows])

    def monitor_binding(self) -> str | None:
        try:
            return self._read_monitor_binding(write=False)
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:
                raise
            # A hot journal left by an interrupted collector transaction
            # needs a writable connection even if no collector has returned.
            return self._read_monitor_binding(write=True)

    def _read_monitor_binding(self, *, write: bool) -> str | None:
        with self.connect(write=write) as connection:
            if (
                connection is None
                or not connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='monitor'"
                ).fetchone()
            ):
                return None
            row = connection.execute("SELECT binding FROM monitor WHERE singleton=1").fetchone()
            return None if row is None else cast(str, row["binding"])

    def set_monitor_binding(self, binding: str | None) -> None:
        with self.connect(write=True) as connection:
            assert connection is not None
            connection.execute(
                "CREATE TABLE IF NOT EXISTS monitor ("
                "singleton INTEGER PRIMARY KEY CHECK (singleton=1), binding TEXT NOT NULL)"
            )
            if binding is None:
                connection.execute("DELETE FROM monitor WHERE singleton=1")
            else:
                connection.execute("INSERT OR REPLACE INTO monitor VALUES (1, ?)", (binding,))

    def history(
        self, device: str, after_ms: int | None, limit: int, *, around_ms: int | None = None
    ) -> History:
        if not 1 <= limit <= MAX_PAGE:
            raise IntakeError("invalid_history_limit", 422)
        with self.connect(write=False) as connection:
            if connection is None:
                raise IntakeError("device_not_found", 404)
            row = self._row(connection, device)
            select = (
                "SELECT event_id,event_ms,quality,gap_ms FROM observation "
                "WHERE device=? AND quality IS NOT NULL "
            )
            if around_ms is not None:
                # One read snapshot. Reserve at least half the page for the
                # anchor and its successors, even with dense earlier samples.
                floor = after_ms if after_ms is not None else 0
                if floor >= around_ms:
                    raise IntakeError("invalid_history_interval", 422)
                observations = connection.execute(
                    select + "AND event_ms>? AND event_ms<? ORDER BY event_ms DESC LIMIT ?",
                    (device, floor, around_ms, limit // 2),
                ).fetchall()
                observations.reverse()
                observations.extend(
                    connection.execute(
                        select + "AND event_ms>=? ORDER BY event_ms LIMIT ?",
                        (device, around_ms, limit - len(observations)),
                    )
                )
            elif after_ms is None:
                observations = connection.execute(
                    select + "ORDER BY event_ms DESC LIMIT ?", (device, limit)
                ).fetchall()
                observations.reverse()
            else:
                observations = connection.execute(
                    select + "AND event_ms>? ORDER BY event_ms LIMIT ?", (device, after_ms, limit)
                ).fetchall()
            items = [
                Observation(event_id=id_, event_ms=ms, readings=json.loads(quality), gap_ms=gap)
                for id_, ms, quality, gap in observations
            ]
            return History(device=self._view(row), items=items)

    def append(self, device: str, batch: Batch) -> WriteReceipt:
        with self.connect(write=True) as connection:
            assert connection is not None
            row = self._row(connection, device)
            profile = DeviceProfile.model_validate_json(row["profile"])
            revision, high, watermark = row["revision"], row["high_ms"], row["watermark_ms"]
            accepted = repeated = 0
            max_clock = int(time() * 1000) + 300_000
            for sample in batch.items:
                if sample.values.keys() - profile.signals.keys():
                    raise IntakeError("unknown_signal", 422)
                if sample.event_ms > max_clock:
                    raise IntakeError("event_clock_in_future", 422)
                data = _json(
                    {
                        name: (0.0 if sample.values.get(name) == 0 else sample.values.get(name))
                        for name in profile.signals
                    }
                )
                prior = connection.execute(
                    "SELECT event_ms,payload FROM observation WHERE device=? AND event_id=?",
                    (device, sample.event_id),
                ).fetchone()
                if prior is not None:
                    if tuple(prior) != (sample.event_ms, data):
                        raise IntakeError("event_identity_conflict")
                    repeated += 1
                    continue
                if watermark is not None and sample.event_ms <= watermark:
                    raise IntakeError("event_time_already_finalized")
                if connection.execute(
                    "SELECT 1 FROM observation WHERE device=? AND event_ms=?",
                    (device, sample.event_ms),
                ).fetchone():
                    raise IntakeError("event_timestamp_conflict")
                connection.execute(
                    "INSERT INTO observation(device,event_id,event_ms,payload) VALUES (?,?,?,?)",
                    (device, sample.event_id, sample.event_ms, data),
                )
                high = max(high if high is not None else sample.event_ms, sample.event_ms)
                accepted += 1

            if not accepted:
                return WriteReceipt(
                    revision=revision,
                    accepted=0,
                    repeated=repeated,
                    finalized=0,
                    watermark_ms=watermark,
                )
            (total,) = connection.execute("SELECT coalesce(sum(total),0) FROM device").fetchone()
            if total + accepted > MAX_RECORDS:
                raise IntakeError("intake_storage_capacity", 507)
            previous_floor = watermark if watermark is not None else 0
            watermark = max(previous_floor, high - profile.lateness_ms)
            finalized = self._finalize(connection, row, profile, watermark, high, accepted)
            if row["total"] + accepted - row["finalized"] - finalized > MAX_PENDING:
                raise IntakeError("intake_reorder_capacity", 507)
            return WriteReceipt(
                revision=revision + 1,
                accepted=accepted,
                repeated=repeated,
                finalized=finalized,
                watermark_ms=watermark,
            )

    def flush(self, device: str, request: Flush) -> WriteReceipt:
        with self.connect(write=True) as connection:
            assert connection is not None
            row = self._row(connection, device)
            revision, high, watermark = row["revision"], row["high_ms"], row["watermark_ms"]
            if revision != request.expected_revision:
                raise IntakeError("intake_revision_changed")
            finalized = 0
            if high is not None and (watermark is None or high > watermark):
                profile = DeviceProfile.model_validate_json(row["profile"])
                finalized = self._finalize(connection, row, profile, high, high)
                watermark = high
                revision += 1
            return WriteReceipt(
                revision=revision,
                accepted=0,
                repeated=0,
                finalized=finalized,
                watermark_ms=watermark,
            )

    @staticmethod
    def _finalize(
        connection: sqlite3.Connection,
        device: sqlite3.Row,
        profile: DeviceProfile,
        watermark: int,
        high: int,
        accepted: int = 0,
    ) -> int:
        state: dict[str, tuple[float, int]] = json.loads(device["state"])
        last = device["last_ms"]
        # The previous watermark is inclusive and committed atomically with
        # quality. No pending event can be at or below that boundary.
        floor = device["watermark_ms"] or 0
        rows = connection.execute(
            "SELECT event_id,event_ms,payload FROM observation "
            "WHERE device=? AND event_ms>? AND event_ms<=? AND quality IS NULL ORDER BY event_ms",
            (profile.id, floor, watermark),
        ).fetchall()
        for id_, ms, payload in rows:
            values: dict[str, float | None] = json.loads(payload)
            gap = (
                ms - last if last is not None and 2 * (ms - last) > 3 * profile.cadence_ms else None
            )
            if gap is not None:
                state.clear()
            readings = {}
            for name, setup in profile.signals.items():
                value = values[name]
                status: Literal["valid", "missing", "invalid_digital", "out_of_range"] = "valid"
                runs = 0
                if value is None:
                    status = "missing"
                elif _CHANNELS[name].kind == "digital" and value not in {0.0, 1.0}:
                    status = "invalid_digital"
                elif (
                    setup.minimum is not None
                    and setup.maximum is not None
                    and not (setup.minimum <= value <= setup.maximum)
                ):
                    status = "out_of_range"
                if status != "valid":
                    state.pop(name, None)
                    value = None
                elif value is not None and _CHANNELS[name].kind == "analog":
                    previous, repeat = state.get(name, (0.0, 0))
                    runs = min(profile.flatline_after, repeat + 1) if value == previous else 1
                    state[name] = (value, runs)
                readings[name] = Quality(
                    value=value, status=status, flatline=runs >= profile.flatline_after
                ).model_dump()
            connection.execute(
                "UPDATE observation SET quality=?,gap_ms=? WHERE device=? AND event_id=?",
                (_json(readings), gap, profile.id, id_),
            )
            last = ms
        connection.execute(
            "UPDATE device SET revision=revision+1, high_ms=?,watermark_ms=?,last_ms=?,state=?, "
            "total=total+?, finalized=finalized+? WHERE id=?",
            (high, watermark, last, _json(state), accepted, len(rows), profile.id),
        )
        return len(rows)
