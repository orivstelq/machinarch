"""Official C-MAPSS FD002/FD004; an engine-cycle experiment without onset labels."""

import io
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from itertools import groupby
from pathlib import Path
from typing import Literal

import numpy as np
from sklearn.cluster import KMeans  # type: ignore[import-untyped]
from threadpoolctl import threadpool_limits  # type: ignore[import-untyped]

from machinarch.learning.equipment import SECOND, Layout, Reading, Series
from machinarch.learning.equipment_sources import Case
from machinarch.telemetry.acquire import DatasetError, hash_file, regular_file
from machinarch.telemetry.profile import ChannelSpec, ClockPolicy, EquipmentProfile

ARCHIVE_SHA = "74bef434a34db25c7bf72e668ea4cd52afe5f2cf8e44367c55a82bfd91a5a34f"
EARLY_CYCLES = 40
REGIMES = tuple(f"condition_{i + 1}" for i in range(6))
type Cycle = tuple[int, int, tuple[float, ...]]


def _cycles(path: Path, member: str) -> Iterator[Cycle]:
    with zipfile.ZipFile(path) as archive, archive.open(member) as stream:
        for line in io.TextIOWrapper(stream, encoding="ascii"):
            values = line.split()
            if len(values) != 26:
                raise DatasetError("unexpected C-MAPSS cycle width")
            unit, cycle = map(int, values[:2])
            yield unit, cycle, tuple(map(float, values[2:]))


def _engines(path: Path, member: str, early: bool) -> dict[int, tuple[Cycle, ...]]:
    engines = {}
    for unit, group in groupby(_cycles(path, member), key=lambda item: item[0]):
        if unit in engines:
            raise DatasetError("C-MAPSS engine observations must be contiguous")
        rows = []
        for expected, row in enumerate(group, 1):
            if row[1] != expected:
                raise DatasetError("C-MAPSS cycles must be consecutive within each engine")
            if not early or expected <= EARLY_CYCLES:
                rows.append(row)
        engines[unit] = tuple(rows)
    return engines


def cmapss_case(path: Path, edition: Literal["fd002", "fd004"]) -> Case:
    path = regular_file(path)
    if hash_file(path, 64 * 1024**2).sha256 != ARCHIVE_SHA:
        raise DatasetError("C-MAPSS requires the pinned official NASA archive")
    train_engines = _engines(path, f"train_{edition.upper()}.txt", early=True)
    names = tuple(f"sensor_{i + 1:02}" for i in range(21))
    profile = EquipmentProfile(
        schema_version=1,
        equipment_id=f"cmapss.{edition}",
        display_name=f"C-MAPSS {edition.upper()}",
        clock=ClockPolicy(column="cycle", basis="civil"),
        cadence_s=1,
        gap_factor=1.5,
        channels=tuple(
            ChannelSpec(name=name, column=name, unit="source", subsystem="engine", kind="analog")
            for name in names
        ),
        model_inputs=names,
    )
    layout = Layout(profile, external_regimes=REGIMES)
    # Settings are used only for assignment; cycle, engine ID and RUL are not predictors.
    settings = np.asarray(
        [row[2][:3] for unit, rows in train_engines.items() if unit % 5 >= 2 for row in rows]
    )
    center = settings.mean(axis=0)
    scale = np.maximum(settings.std(axis=0), 1e-6)
    with threadpool_limits(limits=1):
        fit = KMeans(n_clusters=6, random_state=1749, n_init=10).fit((settings - center) / scale)
    centers = np.asarray(sorted(map(tuple, fit.cluster_centers_)), dtype=np.float64)

    def trace(name: str, rows: tuple[Cycle, ...]) -> Series:
        def read() -> Iterator[Reading]:
            settings = (np.asarray([row[2][:3] for row in rows]) - center) / scale
            assigned = np.argmin(((settings[:, None, :] - centers) ** 2).sum(axis=2), axis=1)
            for (_, cycle, values), regime in zip(rows, assigned, strict=True):
                base = layout.reading(cycle, cycle * SECOND, values[3:], (0,) * 21)
                yield replace(base, regime=REGIMES[int(regime)])

        return Series(name, read)

    def subset(residue: set[int], label: str) -> tuple[Series, ...]:
        return tuple(
            trace(f"{label}-{unit}", rows)
            for unit, rows in train_engines.items()
            if unit % 5 in residue
        )

    def test() -> tuple[Series, ...]:
        return tuple(
            trace(f"test-{unit}", rows)
            for unit, rows in _engines(path, f"test_{edition.upper()}.txt", early=False).items()
        )

    return Case(
        f"cmapss-{edition}",
        layout,
        ARCHIVE_SHA,
        subset({2, 3, 4}, "fit"),
        subset({1}, "monitor"),
        subset({0}, "validation"),
        {"test": test},
        {
            "axis": "engine_cycle",
            "early_cycles": EARLY_CYCLES,
            "settings_center": center.tolist(),
            "settings_scale": scale.tolist(),
            "regime_centers": centers.tolist(),
            "partition_engine_residues": {"fit": [2, 3, 4], "monitor": [1], "validation": [0]},
        },
        cycle_axis=True,
    )
