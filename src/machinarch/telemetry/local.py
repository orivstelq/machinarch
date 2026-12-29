"""Bounded, immutable local datasets with equipment-profile semantics."""

import hashlib
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import closing
from itertools import batched
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal, cast

from pydantic import Field, TypeAdapter

from machinarch.config import ResourceLimits
from machinarch.telemetry import ChannelId
from machinarch.telemetry.acquire import (
    ARCHIVE_LIMIT,
    DatasetError,
    FileDigest,
    Manifest,
    hash_file,
    read_manifest,
    registry,
    regular_file,
    staging,
    stream_digest,
    write_manifest,
)
from machinarch.telemetry.ingest import parquet, peak_rss
from machinarch.telemetry.local_source import SourceRecord, csv_records, parquet_records
from machinarch.telemetry.metropt import MAX_ROWS, Quality, logical_bytes
from machinarch.telemetry.profile import EquipmentProfile, check_json_keys
from machinarch.telemetry.quality import measurement
from machinarch.telemetry.storage import (
    DIGEST_PATTERN,
    MAX_ARTIFACT_BYTES,
    MAX_PART_BYTES,
    MAX_PARTS,
    MAX_QUERY_ROWS,
    MAX_QUERY_SECONDS,
    engine,
    part_name,
)

# isort: split
# Import after ingest sets the default native thread limit.
import polars as pl

type Row = tuple[object, ...]
type SourceFormat = Literal["csv", "parquet"]
IDENTIFIER = TypeAdapter(ChannelId)
BASE = ("source_row", "clock_us", "source_timestamp", "clock_regression")
FLAGS = ("duplicate", "conflicting_duplicate", "gap_us", "flatline_mask", "regime")
BASE_TYPES = (pl.Int64, pl.Int64, pl.String, pl.Boolean)
FLAG_TYPES = (pl.Boolean, pl.Boolean, pl.Int64, pl.UInt64, pl.String)
SQL_BASE = ("BIGINT", "BIGINT", "VARCHAR", "BOOLEAN")
SQL_FLAGS = ("BOOLEAN", "BOOLEAN", "BIGINT", "UBIGINT", "VARCHAR")


class ImportSummary(Manifest):
    gaps: int
    regressions: int
    duplicates: int
    conflicting_duplicates: int
    quality_counts: dict[str, dict[str, int]]
    regime_counts: dict[str, int]
    flatline_counts: dict[str, int]
    elapsed_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    peak_process_rss_bytes: int | None


class LocalPart(Manifest):
    file: Annotated[str, Field(pattern=r"^part-[0-9]{5}\.parquet$")]
    content: FileDigest
    rows: Annotated[int, Field(gt=0)]
    first_clock_us: int
    last_clock_us: int


class LocalDataset(Manifest):
    schema_version: Literal[1] = 1
    dataset_id: ChannelId
    profile: EquipmentProfile
    source_format: SourceFormat
    source_name: Annotated[str, Field(min_length=1, max_length=255)]
    origin: Annotated[str, Field(min_length=1, max_length=512)]
    attribution: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    source: FileDigest
    parts: Annotated[tuple[LocalPart, ...], Field(min_length=1, max_length=MAX_PARTS)]
    rows: Annotated[int, Field(gt=0, le=MAX_ROWS)]
    logical_sha256: Annotated[str, Field(pattern=DIGEST_PATTERN)]
    summary: ImportSummary


def _dataset_dir(root: Path, identity: str) -> Path:
    return registry(root / "local" / IDENTIFIER.validate_python(identity))


def _measurements(profile: EquipmentProfile) -> tuple[str, ...]:
    return tuple(
        f"{prefix}_{index}" for prefix in ("v", "q") for index in range(len(profile.signals))
    )


def _parsed(records: Iterable[SourceRecord], profile: EquipmentProfile) -> Iterator[Row]:
    previous: int | None = None
    source_indexes = {item.name: index for index, item in enumerate(profile.channels)}
    differences = [
        (source_indexes[item.left], source_indexes[item.right]) for item in profile.derived
    ]
    for ordinal, stamp, cells in records:
        try:
            clock = profile.clock.coordinate(stamp)
        except ValueError as exc:
            raise DatasetError(f"invalid clock at source row {ordinal}: {exc}") from exc
        parsed = [
            measurement(text or "", channel.kind == "digital", channel.physical_range)
            for channel, text in zip(profile.channels, cells, strict=True)
        ]
        values = [value for value, _ in parsed]
        codes = [code for _, code in parsed]
        if profile.missing_policy == "reject" and Quality.MISSING in codes:
            raise DatasetError(f"profile rejects missing measurements at source row {ordinal}")
        invalid = tuple(
            text if code > Quality.MISSING else None
            for text, code in zip(cells, codes, strict=True)
        )
        fingerprint = hashlib.sha256(logical_bytes(invalid)).hexdigest() if any(invalid) else ""
        for left, right in differences:
            a, b = values[left], values[right]
            if a is None or b is None:
                values.append(None)
                codes.append(max(codes[left], codes[right]))
            else:
                result = a - b
                values.append(result if isfinite(result) else None)
                codes.append(Quality.VALID if isfinite(result) else Quality.NON_FINITE)
        regression = previous is not None and clock < previous
        previous = clock
        yield ordinal, clock, stamp, regression, *values, *codes, fingerprint


class OrderedRows:
    """Apply event-time quality rules after stable sorting."""

    def __init__(self, profile: EquipmentProfile) -> None:
        self.profile = profile
        self.names = tuple(item.name for item in profile.signals)
        self.analog = [
            index
            for index, item in enumerate(profile.signals)
            if index >= len(profile.channels) or profile.channels[index].kind == "analog"
        ]
        self.flatlines = [0] * len(self.names)
        self.streak = [0] * len(self.names)
        self.quality = [Counter[int]() for _ in self.names]
        self.regimes = Counter[str]()
        self.gap_limit = profile.gap_limit_us
        self.previous_clock: int | None = None
        self.previous: Row = ()
        self.previous_values: tuple[float | None, ...] = ()
        self.previous_regime = "unknown"
        self.gaps = self.regressions = self.duplicates = self.conflicts = 0

    def apply(self, row: Row) -> Row:
        _, clock, _, regression, *measurements = row
        assert isinstance(clock, int) and isinstance(regression, bool)
        count = len(self.names)
        values = cast(tuple[float | None, ...], tuple(measurements[:count]))
        codes = cast(tuple[int, ...], tuple(measurements[count : count * 2]))
        self.regressions += regression
        for totals, code in zip(self.quality, codes, strict=True):
            totals[code] += 1
        delta = 0 if self.previous_clock is None else clock - self.previous_clock
        gap = delta > self.gap_limit
        if gap and self.profile.gap_policy == "reject":
            raise DatasetError(f"profile rejects a clock gap at source row {row[0]}")
        self.gaps += gap
        duplicate = clock == self.previous_clock
        conflict = duplicate and tuple(measurements) != self.previous
        self.duplicates += duplicate
        self.conflicts += conflict

        regime = "unknown"
        mask = 0
        if conflict:
            self.streak = [0] * count
            self.previous_values = ()
            self.previous_regime = "unknown"
        if not duplicate:
            current = self.profile.regime(dict(zip(self.names, values, strict=True)))
            contiguous = not gap and not regression
            regime = current
            if contiguous and "unknown" not in (current, self.previous_regime):
                if current != self.previous_regime:
                    regime = "transition"
            for index in self.analog:
                value = values[index]
                if (
                    contiguous
                    and self.previous_values
                    and value == self.previous_values[index]
                    and value is not None
                ):
                    self.streak[index] += 1
                else:
                    self.streak[index] = int(value is not None)
                if self.streak[index] >= self.profile.flatline_after:
                    mask |= 1 << index
                    self.flatlines[index] += 1
            self.previous_regime = current
            self.previous_values = values
            self.previous = tuple(measurements)
        self.previous_clock = clock
        self.regimes[regime] += 1
        return (*row[:-1], duplicate, conflict, delta if gap else 0, mask, regime)

    def summary(self, elapsed: float) -> ImportSummary:
        return ImportSummary(
            gaps=self.gaps,
            regressions=self.regressions,
            duplicates=self.duplicates,
            conflicting_duplicates=self.conflicts,
            quality_counts={
                name: {code.name.lower(): counts[code] for code in Quality}
                for name, counts in zip(self.names, self.quality, strict=True)
            },
            regime_counts=dict(self.regimes),
            flatline_counts={self.names[index]: self.flatlines[index] for index in self.analog},
            elapsed_seconds=elapsed,
            peak_process_rss_bytes=peak_rss(),
        )


def _write_parts(
    folder: Path,
    rows: Iterable[Row],
    names: tuple[str, ...],
    types: tuple[type[pl.DataType], ...],
    batch_size: int,
) -> tuple[LocalPart, ...]:
    parts = []
    size = 0
    for index, batch in enumerate(batched(rows, batch_size)):
        name = part_name(index)
        clocks = cast(tuple[int, ...], tuple(row[1] for row in batch))
        content = parquet(folder / name, list(batch), names, types)
        size += content.bytes
        if size > MAX_ARTIFACT_BYTES:
            raise DatasetError("local dataset exceeds the Parquet byte budget")
        parts.append(
            LocalPart(
                file=name,
                content=content,
                rows=len(batch),
                first_clock_us=min(clocks),
                last_clock_us=max(clocks),
            )
        )
    if not parts:
        raise DatasetError("source contains no observations")
    return tuple(parts)


def _ordered(
    folder: Path, parts: tuple[LocalPart, ...], limits: ResourceLimits, batch_size: int
) -> Iterator[Row]:
    files = [folder / part.file for part in parts]
    with engine(limits, folder / "spill", files) as connection:
        connection.execute(
            "SELECT * FROM read_parquet(?) ORDER BY clock_us, source_row",
            [[str(path) for path in files]],
        )
        while batch := connection.fetchmany(batch_size):
            yield from batch


def _scan(
    folder: Path,
    profile: EquipmentProfile,
    parts: tuple[LocalPart, ...],
    limits: ResourceLimits,
) -> Iterator[Row]:
    files = [folder / part.file for part in parts]
    count = len(profile.signals)
    columns = (*BASE, *_measurements(profile), *FLAGS)
    sql_types = (*SQL_BASE, *("DOUBLE",) * count, *("UTINYINT",) * count, *SQL_FLAGS)
    previous: tuple[int, int] | None = None
    with TemporaryDirectory(prefix="machinarch-local-") as scratch:
        with engine(limits, Path(scratch) / "spill", files) as connection:
            for part, path in zip(parts, files, strict=True):
                connection.execute(
                    "SELECT * FROM read_parquet(?) ORDER BY clock_us, source_row", [str(path)]
                )
                schema = tuple((item[0], str(item[1])) for item in connection.description)
                if schema != tuple(zip(columns, sql_types, strict=True)):
                    raise DatasetError("local Parquet schema differs from the equipment profile")
                rows = 0
                first = last = None
                while batch := connection.fetchmany(min(limits.max_batch_rows, 1024)):
                    for row in batch:
                        ordinal, clock = row[:2]
                        key = (clock, ordinal)
                        if previous is not None and key <= previous:
                            raise DatasetError("local Parquet observations are out of order")
                        if first is None:
                            first = clock
                        previous = key
                        last = clock
                        rows += 1
                        yield row
                if (rows, first, last) != (part.rows, part.first_clock_us, part.last_clock_us):
                    raise DatasetError("local Parquet contents differ from the manifest bounds")


def _digest(rows: Iterable[Row]) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    for row in rows:
        digest.update(logical_bytes(row))
        count += 1
    return count, digest.hexdigest()


def import_local(
    root: Path,
    identity: str,
    source: Path,
    profile: EquipmentProfile,
    limits: ResourceLimits,
    *,
    origin: str,
    attribution: str | None = None,
) -> LocalDataset:
    source = regular_file(registry(source))
    suffix = source.suffix.lower()
    if suffix not in {".csv", ".parquet"}:
        raise DatasetError("local import accepts .csv and .parquet sources")
    if (
        not origin.strip()
        or len(origin) > 512
        or (attribution is not None and (not attribution.strip() or len(attribution) > 512))
    ):
        raise DatasetError(
            "provide a source origin and optional attribution of at most 512 characters"
        )
    source_format: SourceFormat = "csv" if suffix == ".csv" else "parquet"
    if pl.thread_pool_size() > limits.max_workers:
        raise DatasetError("Polars thread pool exceeds max_workers")
    batch_size = min(limits.max_batch_rows, 8192, limits.max_memory_mib * 16)
    count = len(profile.signals)
    columns = (*BASE, *_measurements(profile))
    types = (*BASE_TYPES, *(pl.Float64,) * count, *(pl.UInt8,) * count)
    ordered = OrderedRows(profile)
    started = time.perf_counter()
    with staging(_dataset_dir(root, identity)) as folder:
        kept = folder / f"source.{source_format}"
        with source.open("rb") as original, kept.open("xb") as copied:
            source_digest = stream_digest(original, ARCHIVE_LIMIT, copied)
        with TemporaryDirectory(prefix="sort-", dir=folder) as directory:
            scratch = Path(directory)
            records = (
                csv_records(kept, profile)
                if source_format == "csv"
                else parquet_records(kept, profile, limits, scratch / "source-spill")
            )
            # Close the source before staging cleanup, including on rejected rows.
            with closing(records):
                staged = _write_parts(
                    scratch,
                    _parsed(records, profile),
                    (*columns, "invalid_token_digest"),
                    (*types, pl.String),
                    batch_size,
                )
            digest = hashlib.sha256()

            def normalized_rows() -> Iterator[Row]:
                for row in _ordered(scratch, staged, limits, batch_size):
                    normalized = ordered.apply(row)
                    digest.update(logical_bytes(normalized))
                    yield normalized

            parts = _write_parts(
                folder, normalized_rows(), (*columns, *FLAGS), (*types, *FLAG_TYPES), batch_size
            )
        rows, logical = _digest(_scan(folder, profile, parts, limits))
        if rows != sum(part.rows for part in staged) or logical != digest.hexdigest():
            raise DatasetError("local dataset failed prepublication logical verification")
        manifest = LocalDataset(
            dataset_id=identity,
            profile=profile,
            source_format=source_format,
            source_name=source.name,
            origin=origin,
            attribution=attribution,
            source=source_digest,
            parts=parts,
            rows=rows,
            logical_sha256=logical,
            summary=ordered.summary(time.perf_counter() - started),
        )
        write_manifest(folder / "manifest.json", manifest)
    return manifest


def open_local(root: Path, identity: str) -> tuple[Path, LocalDataset]:
    folder = _dataset_dir(root, identity)
    blob = read_manifest(folder / "manifest.json")
    check_json_keys(blob)
    manifest = LocalDataset.model_validate_json(blob)
    if (
        identity != manifest.dataset_id
        or sum(part.rows for part in manifest.parts) != manifest.rows
        or sum(part.content.bytes for part in manifest.parts) > MAX_ARTIFACT_BYTES
    ):
        raise DatasetError("invalid local dataset manifest identity, row count, or size")
    if hash_file(folder / f"source.{manifest.source_format}", ARCHIVE_LIMIT) != manifest.source:
        raise DatasetError("local source integrity mismatch")
    for index, part in enumerate(manifest.parts):
        if part.file != part_name(index) or part.first_clock_us > part.last_clock_us:
            raise DatasetError("invalid local part metadata")
        if index and part.first_clock_us < manifest.parts[index - 1].last_clock_us:
            raise DatasetError("local parts are out of order")
        if hash_file(folder / part.file, MAX_PART_BYTES) != part.content:
            raise DatasetError("local Parquet part integrity mismatch")
    return folder, manifest


def verify_local(root: Path, identity: str, limits: ResourceLimits) -> LocalDataset:
    folder, manifest = open_local(root, identity)
    if _digest(_scan(folder, manifest.profile, manifest.parts, limits)) != (
        manifest.rows,
        manifest.logical_sha256,
    ):
        raise DatasetError("local dataset logical integrity mismatch")
    return manifest


def local_rows(
    folder: Path, manifest: LocalDataset, limits: ResourceLimits, start: int, end: int
) -> Iterator[Row]:
    parts = tuple(
        part for part in manifest.parts if part.first_clock_us < end and part.last_clock_us >= start
    )
    for row in _scan(folder, manifest.profile, parts, limits):
        clock = row[1]
        assert isinstance(clock, int)
        if clock >= end:
            break
        if clock >= start:
            yield row


def query_local(
    root: Path,
    identity: str,
    limits: ResourceLimits,
    start: str,
    end: str,
    limit: int = MAX_QUERY_ROWS,
) -> Iterator[dict[str, object]]:
    folder, manifest = open_local(root, identity)
    profile = manifest.profile
    first, last = profile.clock.coordinate(start), profile.clock.coordinate(end)
    if not 0 < last - first <= MAX_QUERY_SECONDS * 1_000_000 or not 1 <= limit <= MAX_QUERY_ROWS:
        raise DatasetError(
            "query requires an increasing interval up to 31 days and a valid row limit"
        )
    names = tuple(item.name for item in profile.signals)
    count = len(names)
    emitted = 0
    for row in local_rows(folder, manifest, limits, first, last):
        yield {
            **dict(zip(BASE, row[:4], strict=True)),
            "values": dict(zip(names, row[4 : 4 + count], strict=True)),
            "quality": dict(zip(names, row[4 + count : 4 + count * 2], strict=True)),
            **dict(zip(FLAGS, row[4 + count * 2 :], strict=True)),
        }
        emitted += 1
        if emitted == limit:
            break
