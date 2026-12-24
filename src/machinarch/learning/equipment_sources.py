"""Independent chronological traces for equipment runs and pinned benchmarks."""

import csv
import io
import re
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import islice, pairwise
from pathlib import Path
from typing import cast

from pydantic import JsonValue

from machinarch.config import ResourceLimits
from machinarch.learning.equipment import SECOND, WINDOW, Layout, Reading, Series
from machinarch.learning.pipeline import Data
from machinarch.learning.protocol import DatasetKind, Partition, Protocol
from machinarch.learning.runs import _real_events
from machinarch.learning.synthetic import Event, events
from machinarch.neural.protocol import FreshData, experiment
from machinarch.telemetry.acquire import DatasetError, Manifest, hash_file, regular_file
from machinarch.telemetry.local import LocalDataset, local_rows, open_local
from machinarch.telemetry.metropt import Quality, clock_seconds
from machinarch.telemetry.profile import (
    ChannelSpec,
    ClockPolicy,
    EquipmentProfile,
    Preset,
    preset_profile,
)
from machinarch.telemetry.quality import measurement

SKAB_SHA = "f25251d08c21ecdb6654e2df6c54053baaea2c8263de45bfd05c4852eca89592"
SKAB_SIZE = 16 * 1024**2
SKAB_SIGNALS = (
    ("accel1", "Accelerometer1RMS", "g"),
    ("accel2", "Accelerometer2RMS", "g"),
    ("current", "Current", "A"),
    ("pressure", "Pressure", "bar"),
    ("temperature", "Temperature", "degC"),
    ("thermocouple", "Thermocouple", "degC"),
    ("voltage", "Voltage", "V"),
    ("flow", "Volume Flow RateRMS", "L/min"),
)


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    layout: Layout
    identity: str
    fit: tuple[Series, ...]
    monitor: tuple[Series, ...]
    validation: tuple[Series, ...]
    tests: dict[str, Callable[[], tuple[Series, ...]]]
    geometry: dict[str, JsonValue]
    conditional: bool = False
    cycle_axis: bool = False


class Split(Manifest):
    fit_start: str
    monitor_start: str
    validation_start: str
    test_start: str
    end: str


def equipment_rows(
    folder: Path,
    manifest: LocalDataset,
    layout: Layout,
    limits: ResourceLimits,
    start: int,
    end: int,
) -> Iterator[Reading]:
    count = len(layout.names)
    for row in local_rows(folder, manifest, limits, start, end):
        ordinal, clock = cast(tuple[int, int], row[:2])
        values = cast(tuple[float | None, ...], row[4 : 4 + count])
        codes = cast(tuple[int, ...], row[4 + count : 4 + count * 2])
        yield layout.reading(ordinal, clock, values, codes, cast(bool, row[3]))


def local_case(
    root: Path, name: str, split: Split, limits: ResourceLimits, protocol: Protocol
) -> Case:
    folder, manifest = open_local(root, name)
    profile = manifest.profile
    layout = Layout(profile)
    clocks = tuple(
        profile.clock.coordinate(stamp)
        for stamp in (
            split.fit_start,
            split.monitor_start,
            split.validation_start,
            split.test_start,
            split.end,
        )
    )
    embargo = max(protocol.embargo_seconds * SECOND, WINDOW * layout.gap)
    if any(end <= start + (embargo if i else 0) for i, (start, end) in enumerate(pairwise(clocks))):
        raise DatasetError("equipment partitions must be chronological and leave room for embargo")

    def part(index: int, label: str) -> Series:
        return Series(
            label,
            lambda: equipment_rows(
                folder, manifest, layout, limits, clocks[index], clocks[index + 1]
            ),
            eligible_from=clocks[index] + (embargo if index else 0),
        )

    return Case(
        name,
        layout,
        manifest.logical_sha256,
        (part(0, "fit"),),
        (part(1, "monitor"),),
        (part(2, "validation"),),
        {"test": lambda: (part(3, "test"),)},
        {**split.model_dump(), "embargo_us": embargo},
    )


def frozen_case(name: DatasetKind, root: Path, limits: ResourceLimits, protocol: Protocol) -> Case:
    data = Data.open(name, protocol, limits, root)
    layout = Layout(preset_profile(Preset(name)))
    temporal = experiment(protocol)
    boundary = clock_seconds(
        temporal.synthetic_monitor_start if name == "synthetic" else temporal.metropt3_monitor_start
    )
    split = protocol.split(name)

    def part(
        source: Data,
        phase: Partition,
        label: str,
        begin: int,
        end: int,
        embargo: int,
        truth: tuple[Event, ...] | None = None,
    ) -> Series:
        def read() -> Iterator[Reading]:
            for row in source.partition(phase):
                if row.clock >= end:
                    break
                if row.clock < begin:
                    continue
                values = row.measurements or (*row.analog, row.comp, row.outlet)
                codes = row.quality_codes or tuple(
                    int(Quality.MISSING if value is None else Quality.VALID) for value in values
                )
                yield layout.reading(
                    row.source_row,
                    row.clock * SECOND,
                    values,
                    codes,
                    row.acquisition_clock_regression,
                )

        labels = (
            None
            if truth is None
            else tuple(Event(item.label, item.start * SECOND, item.end * SECOND) for item in truth)
        )
        return Series(label, read, labels, (begin + embargo) * SECOND)

    def evaluation(phase: Partition, source: Data, label: str) -> tuple[Series, ...]:
        first, last = split.bounds(phase)
        truth = events(protocol, phase) if name == "synthetic" else _real_events(protocol, phase)
        return (part(source, phase, label, first, last, protocol.embargo_seconds, truth),)

    fit_start, fit_end = split.bounds("train")
    tests: dict[str, Callable[[], tuple[Series, ...]]] = {
        "test": lambda: evaluation("test", data, "test"),
    }
    if name == "synthetic":
        tests["fresh"] = lambda: evaluation("test", FreshData(data, temporal), "seed-91027")
    return Case(
        name,
        layout,
        data.identity,
        (part(data, "train", "fit", fit_start, boundary, 0),),
        (part(data, "train", "monitor", boundary, fit_end, temporal.internal_embargo_seconds),),
        evaluation("validation", data, "validation"),
        tests,
        {
            **split.model_dump(),
            "monitor_start": boundary,
            "embargo_seconds": protocol.embargo_seconds,
        },
        name == "metropt3",
    )


def skab_case(path: Path) -> Case:
    path = regular_file(path)
    if hash_file(path, SKAB_SIZE).sha256 != SKAB_SHA:
        raise DatasetError("SKAB requires the pinned publisher Kaggle v1 archive")
    profile = EquipmentProfile(
        schema_version=1,
        equipment_id="skab.pump",
        display_name="SKAB water loop",
        clock=ClockPolicy(column="datetime", basis="civil"),
        cadence_s=1,
        gap_factor=1.5,
        channels=tuple(
            ChannelSpec(name=name, column=column, unit=unit, subsystem="loop", kind="analog")
            for name, column, unit in SKAB_SIGNALS
        ),
        model_inputs=tuple(name for name, _, _ in SKAB_SIGNALS),
    )
    layout = Layout(profile)
    normal = "SKAB/anomaly-free/anomaly-free.csv"
    with zipfile.ZipFile(path) as archive:
        groups = {
            group: sorted(
                (
                    name
                    for name in archive.namelist()
                    if re.fullmatch(rf"SKAB/{group}/[0-9]+\.csv", name)
                ),
                key=lambda name: int(Path(name).stem),
            )
            for group in ("other", "valve1", "valve2")
        }
        if tuple(map(len, groups.values())) != (14, 16, 4):
            raise DatasetError("SKAB trial inventory differs from the frozen edition")

    def records(name: str) -> Iterator[dict[str, str]]:
        with zipfile.ZipFile(path) as archive, archive.open(name) as stream:
            yield from csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8"), delimiter=";")

    def clock(stamp: str) -> int:
        return clock_seconds(stamp.replace(" ", "T")) * SECOND

    def read(name: str, start: int = 0, end: int | None = None) -> Iterator[Reading]:
        prior: int | None = None
        for index, row in enumerate(islice(records(name), start, end), start + 1):
            stamp = clock(row["datetime"])
            pairs = tuple(measurement(row[column], False, None) for _, column, _ in SKAB_SIGNALS)
            yield layout.reading(
                index,
                stamp,
                tuple(result[0] for result in pairs),
                tuple(result[1] for result in pairs),
                prior is not None and stamp < prior,
            )
            prior = stamp

    def trace(name: str) -> Series:
        truth: list[Event] = []
        start = previous = None
        for row in records(name):
            current = clock(row["datetime"])
            if previous is not None and current < previous:
                raise DatasetError("SKAB labels regress in source time")
            positive = row["anomaly"] == "1.0"
            if row["anomaly"] not in {"0.0", "1.0"}:
                raise DatasetError("invalid SKAB annotation token")
            # A missing timestamp does not provide evidence of a new fault onset.
            if start is not None and not positive:
                assert previous is not None
                truth.append(Event(f"{name}:{len(truth) + 1}", start, previous + SECOND))
                start = None
            if positive and start is None:
                start = current
            previous = current
        if start is not None:
            assert previous is not None
            truth.append(Event(f"{name}:{len(truth) + 1}", start, previous + SECOND))
        return Series(name, lambda: read(name), tuple(truth))

    split = 3 * sum(1 for _ in records(normal)) // 4
    first_monitor = next(islice(records(normal), split, None))
    validation = tuple(name for group in groups.values() for name in group[: len(group) // 3])
    test = tuple(name for group in groups.values() for name in group[len(group) // 3 :])
    return Case(
        "skab-v1",
        layout,
        SKAB_SHA,
        (Series("fit", lambda: read(normal, end=split)),),
        (
            Series(
                "monitor",
                lambda: read(normal, start=split),
                eligible_from=clock(first_monitor["datetime"]) + 240 * SECOND,
            ),
        ),
        tuple(map(trace, validation)),
        {"test": lambda: tuple(map(trace, test))},
        {"fit_rows": split, "validation": list(validation), "test": list(test)},
    )
