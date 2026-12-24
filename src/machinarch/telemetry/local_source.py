"""Bounded CSV and Parquet adapters for equipment-profile imports."""

import csv
from collections.abc import Generator
from datetime import UTC, timedelta
from pathlib import Path

from machinarch.config import ResourceLimits
from machinarch.telemetry.acquire import DatasetError
from machinarch.telemetry.metropt import EPOCH, MAX_LINE, MAX_ROWS
from machinarch.telemetry.profile import EquipmentProfile
from machinarch.telemetry.storage import engine

type SourceRecord = tuple[int, str, tuple[str | None, ...]]
PARQUET_BATCH = 128
MAX_FIELD_BYTES = 4096
MAX_PARQUET_FIELDS = 256


def quoted(column: str) -> str:
    return '"' + column.replace('"', '""') + '"'


def source_columns(profile: EquipmentProfile) -> tuple[str, ...]:
    return (profile.clock.column, *(item.column for item in profile.channels))


def csv_records(path: Path, profile: EquipmentProfile) -> Generator[SourceRecord, None, None]:
    with path.open("rb") as source:
        raw_header = source.readline(MAX_LINE + 1)
        if len(raw_header) > MAX_LINE:
            raise DatasetError("CSV header exceeds the line byte limit")
        try:
            header = next(csv.reader([raw_header.decode("utf-8-sig")], strict=True))
        except (csv.Error, UnicodeError) as exc:
            raise DatasetError("invalid UTF-8 CSV header") from exc
        if len(set(header)) != len(header) or not set(source_columns(profile)) <= set(header):
            raise DatasetError("CSV header has duplicate fields or missing profile columns")
        stamp, *channels = (header.index(column) for column in source_columns(profile))
        ordinal = 0
        while raw := source.readline(MAX_LINE + 1):
            ordinal += 1
            if len(raw) > MAX_LINE or ordinal > MAX_ROWS:
                raise DatasetError(f"CSV resource limit at source row {ordinal}")
            try:
                cells = next(csv.reader([raw.decode("utf-8")], strict=True))
            except (csv.Error, UnicodeError) as exc:
                raise DatasetError(f"invalid UTF-8 CSV at source row {ordinal}") from exc
            if len(cells) != len(header):
                raise DatasetError(f"CSV field count differs from the header at row {ordinal}")
            yield ordinal, cells[stamp], tuple(cells[index] for index in channels)


def parquet_records(
    path: Path,
    profile: EquipmentProfile,
    limits: ResourceLimits,
    spill: Path,
) -> Generator[SourceRecord, None, None]:
    columns = source_columns(profile)
    with engine(limits, spill, [path]) as connection:
        metadata = connection.execute(
            "SELECT num_rows FROM parquet_file_metadata(?)",
            [str(path)],
        ).fetchone()
        if metadata is None or not 1 <= metadata[0] <= MAX_ROWS:
            raise DatasetError("Parquet source is empty or exceeds the row limit")
        # Examine source names before DuckDB de-duplicates them for SQL.
        schema = connection.execute(
            "SELECT name, num_children, logical_type FROM parquet_schema(?) LIMIT ?",
            [str(path), MAX_PARQUET_FIELDS + 2],
        ).fetchall()
        fields = schema[1:]
        raw_names = {name.lower() for name, _, _ in fields}
        if (
            not fields
            or len(fields) > MAX_PARQUET_FIELDS
            or len(raw_names) != len(fields)
            or "file_row_number" in raw_names
            or any(children for _, children, _ in fields)
        ):
            raise DatasetError("Parquet must be a bounded flat table with unique source columns")
        sql = "read_parquet(?, file_row_number = true)"
        connection.execute(f"SELECT * FROM {sql} LIMIT 0", [str(path)])
        types = {item[0]: str(item[1]) for item in connection.description}
        if any(column not in types for column in columns):
            raise DatasetError("Parquet is missing profile columns")
        clock_type = types[columns[0]]
        logical_clock = next((logical for name, _, logical in fields if name == columns[0]), None)
        if clock_type not in {
            "VARCHAR",
            "TIMESTAMP",
            "TIMESTAMP_MS",
            "TIMESTAMP_S",
            "TIMESTAMP WITH TIME ZONE",
        } or (logical_clock is not None and "NANOS=NanoSeconds(" in logical_clock):
            raise DatasetError(
                "Parquet clock must be text or a timestamp up to microsecond precision"
            )
        projected = []
        for column in columns:
            identifier = quoted(column)
            kind = types[column]
            if (
                column != columns[0]
                and kind
                not in {
                    "VARCHAR",
                    "BOOLEAN",
                    "TINYINT",
                    "SMALLINT",
                    "INTEGER",
                    "BIGINT",
                    "HUGEINT",
                    "UTINYINT",
                    "USMALLINT",
                    "UINTEGER",
                    "UBIGINT",
                    "UHUGEINT",
                    "FLOAT",
                    "DOUBLE",
                }
                and not kind.startswith("DECIMAL(")
            ):
                raise DatasetError("Parquet signal columns must be text, boolean, or numeric")
            if column == columns[0] and kind != "VARCHAR":
                identifier = f"epoch_us({identifier})"
            elif kind == "VARCHAR":
                identifier = (
                    f"CASE WHEN strlen({identifier}) > {MAX_FIELD_BYTES} "
                    f"THEN error('Parquet field exceeds the byte limit') ELSE {identifier} END"
                )
            projected.append(identifier)
        connection.execute(
            f"SELECT file_row_number, {', '.join(projected)} FROM {sql} "
            "ORDER BY file_row_number LIMIT ?",
            [str(path), MAX_ROWS + 1],
        )
        while batch := connection.fetchmany(min(limits.max_batch_rows, PARQUET_BATCH)):
            for index, stamp, *cells in batch:
                if index >= MAX_ROWS:
                    raise DatasetError("Parquet source exceeds the row limit")
                if isinstance(stamp, int):
                    try:
                        clock = EPOCH + timedelta(microseconds=stamp)
                    except OverflowError as exc:
                        raise DatasetError(
                            f"timestamp out of range at source row {index + 1}"
                        ) from exc
                    if clock_type == "TIMESTAMP WITH TIME ZONE":
                        clock = clock.replace(tzinfo=UTC)
                    stamp = clock.isoformat()
                if not isinstance(stamp, str):
                    raise DatasetError(f"missing or invalid timestamp at source row {index + 1}")
                readings = tuple(
                    str(int(cell))
                    if isinstance(cell, bool) and channel.kind == "digital"
                    else None
                    if cell is None
                    else str(cell)
                    for cell, channel in zip(cells, profile.channels, strict=True)
                )
                yield index + 1, stamp, readings
