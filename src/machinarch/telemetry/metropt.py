"""Source-specific schemas, bounded CSV framing and clock interpretation."""

import csv
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from enum import IntEnum, StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from machinarch.telemetry import TelemetrySample, Validity
from machinarch.telemetry.acquire import DatasetError, regular_file

CLOCK = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}")
INDEX = re.compile(r"[0-9]{1,18}")
EPOCH = datetime(1970, 1, 1)
MAX_LINE = 4096
MAX_ROWS = 2_000_000
Ambiguity = Literal["reject", "earlier", "later"]


@dataclass(frozen=True)
class Channel:
    source: str
    name: str
    unit: str
    kind: Literal["analog", "digital"]


CHANNELS = (
    Channel("TP2", "tp2", "bar", "analog"),
    Channel("TP3", "tp3", "bar", "analog"),
    Channel("H1", "h1", "bar", "analog"),
    Channel("DV_pressure", "dv_pressure", "bar", "analog"),
    Channel("Reservoirs", "reservoirs", "bar", "analog"),
    Channel("Oil_temperature", "oil_temperature", "degC", "analog"),
    Channel("Motor_current", "motor_current", "A", "analog"),
    Channel("COMP", "comp", "1", "digital"),
    Channel("DV_eletric", "dv_electric", "1", "digital"),
    Channel("Towers", "towers", "1", "digital"),
    Channel("MPG", "mpg", "1", "digital"),
    Channel("LPS", "lps", "1", "digital"),
    Channel("Pressure_switch", "pressure_switch", "1", "digital"),
    Channel("Oil_level", "oil_level", "1", "digital"),
    Channel("Caudal_impulses", "caudal_impulses", "1", "digital"),
)
CHANNEL_NAMES = tuple(channel.name for channel in CHANNELS)
HEADER = ("", "timestamp", *(channel.source for channel in CHANNELS))


class Quality(IntEnum):
    VALID = 0
    MISSING = 1
    NON_NUMERIC = 2
    NON_FINITE = 3
    INVALID_DIGITAL = 4
    OUT_OF_RANGE = 5


class Regime(StrEnum):
    LOADED = "loaded"
    OFF_OR_OFFLOADED = "off_or_offloaded"
    TRANSITION = "transition"
    UNKNOWN = "unknown"


def valve_state(comp: float | None, outlet: float | None) -> Regime:
    if comp == 0 and outlet == 1:
        return Regime.LOADED
    if comp == 1 and outlet == 0:
        return Regime.OFF_OR_OFFLOADED
    return Regime.UNKNOWN


@lru_cache(maxsize=32)
def get_zone(name: str) -> tzinfo:
    if name == "UTC":
        return UTC
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise DatasetError(f"unknown or unavailable IANA timezone: {name!r}") from exc


def clock_seconds(source: str, zone: tzinfo | None = None, ambiguity: Ambiguity = "reject") -> int:
    if not CLOCK.fullmatch(source):
        raise DatasetError("expected a second-resolution local clock string")
    civil = datetime.fromisoformat(source)
    if zone is None:
        return (civil - EPOCH) // timedelta(seconds=1)
    return (localize(civil, zone, ambiguity).replace(tzinfo=None) - EPOCH) // timedelta(seconds=1)


def localize(civil: datetime, zone: tzinfo, ambiguity: Ambiguity) -> datetime:
    """Resolve a naive civil time against an explicitly selected timezone."""
    candidates = set()
    for fold in (0, 1):
        aware = civil.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if aware.astimezone(zone).replace(tzinfo=None) == civil:
            candidates.add(aware)
    if not candidates:
        raise DatasetError("nonexistent local clock time under the timezone assumption")
    if len(candidates) > 1 and ambiguity == "reject":
        raise DatasetError("ambiguous local clock time under the timezone assumption")
    return max(candidates) if ambiguity == "later" else min(candidates)


def to_sample(
    record: Mapping[str, object],
    channel: str,
    assumed_timezone: str | None,
    ambiguity: Ambiguity = "reject",
) -> TelemetrySample:
    """Adapt one verified wide row to the unchanged M0 aware sample contract."""
    if channel not in CHANNEL_NAMES:
        raise DatasetError("unknown telemetry channel")
    if assumed_timezone is None:
        raise DatasetError("M0 samples require a timezone assumption for source-local data")
    clock = record["source_timestamp"]
    if not isinstance(clock, str):
        raise DatasetError("invalid source clock representation")
    seconds = clock_seconds(clock, get_zone(assumed_timezone), ambiguity)
    timestamp = (EPOCH + timedelta(seconds=seconds)).replace(tzinfo=UTC)
    code = record[f"{channel}_quality"]
    if not isinstance(code, int) or isinstance(code, bool):
        raise DatasetError("invalid channel quality code")
    quality = Quality(code)
    validity = {
        Quality.VALID: Validity.VALID,
        Quality.MISSING: Validity.MISSING,
    }.get(quality, Validity.SENSOR_FAULT)
    return TelemetrySample.model_validate(
        {"timestamp": timestamp, "channel": channel, "value": record[channel], "validity": validity}
    )


SourceRow = tuple[int, int, str, int, tuple[str, ...]]


def source_rows(
    path: Path, zone: tzinfo | None = None, ambiguity: Ambiguity = "reject"
) -> Iterator[SourceRow]:
    with regular_file(path).open("rb") as stream:
        header = stream.readline(MAX_LINE + 1).decode("utf-8-sig")
        fields = tuple(next(csv.reader([header], strict=True), []))
        accepted = [HEADER, ("index", *HEADER[1:]), ("Unnamed: 0", *HEADER[1:])]
        if len(header) > MAX_LINE or fields not in accepted:
            raise DatasetError("unexpected MetroPT-3 CSV header")
        ordinal = 0
        while raw := stream.readline(MAX_LINE + 1):
            ordinal += 1
            if len(raw) > MAX_LINE or ordinal > MAX_ROWS:
                raise DatasetError(f"CSV resource limit at source row {ordinal}")
            try:
                cells = next(csv.reader([raw.decode("utf-8")], strict=True))
                if len(cells) != len(HEADER) or not INDEX.fullmatch(cells[0]):
                    raise DatasetError("unexpected field count or source index")
                timestamp = cells[1]
                yield (
                    ordinal,
                    int(cells[0]),
                    timestamp,
                    clock_seconds(timestamp, zone, ambiguity),
                    tuple(cells[2:]),
                )
            except (UnicodeError, csv.Error, ValueError, OverflowError) as exc:
                raise DatasetError(f"source row {ordinal}: {exc}") from exc


def logical_bytes(row: tuple[object, ...]) -> bytes:
    return (
        json.dumps(row, allow_nan=False, ensure_ascii=True, separators=(",", ":")) + "\n"
    ).encode()
