"""New model artifacts, causal leakage guards and evaluation semantics."""

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from machinarch.learning.detectors import DetectorId
from machinarch.learning.equipment import SECOND, CausalWindows, Layout, Reading, Series
from machinarch.learning.equipment_artifact import load
from machinarch.learning.equipment_metrics import affiliation
from machinarch.learning.equipment_runs import train_case
from machinarch.learning.equipment_sources import Case
from machinarch.learning.metrics import Timeline, incidents
from machinarch.learning.protocol import frozen_protocol
from machinarch.neural.model import execution
from machinarch.streaming.alarms import Alarm, IncidentMachine
from machinarch.telemetry.acquire import DatasetError
from machinarch.telemetry.profile import ChannelSpec, ClockPolicy, EquipmentProfile


def _layout() -> Layout:
    return Layout(
        EquipmentProfile(
            schema_version=1,
            equipment_id="pump",
            display_name="Test pump",
            clock=ClockPolicy(column="time", basis="offset"),
            cadence_s=1,
            gap_factor=1.5,
            channels=(
                ChannelSpec(
                    name="inlet", unit="bar", subsystem="wet", column="input", kind="analog"
                ),
                ChannelSpec(
                    name="outlet", unit="bar", subsystem="wet", column="output", kind="analog"
                ),
            ),
            model_inputs=("outlet", "inlet"),
        )
    )


def _series(layout: Layout, name: str, seed: int, shift: float = 0) -> Series:
    rng = np.random.default_rng(seed)
    rows = tuple(
        layout.reading(i + 1, i * SECOND, tuple(map(float, values)), (0, 0))
        for i, values in enumerate(rng.normal(size=(256, 2)) + shift)
    )
    return Series(name, lambda: iter(rows))


def test_equipment_fit_ignores_future_and_freezes_compatible_weights(tmp_path: Path) -> None:
    layout = _layout()
    protocol = frozen_protocol()

    def forbidden() -> tuple[Series, ...]:
        pytest.fail("fit opened held-out observations")

    case = Case(
        "pump",
        layout,
        "1" * 64,
        (_series(layout, "fit", 1),),
        (_series(layout, "monitor", 2),),
        (_series(layout, "calibration", 3),),
        {"test": forbidden},
        {},
    )
    left, right = tmp_path / "left", tmp_path / "right"
    kinds = (DetectorId.MAD, DetectorId.TCN)
    fit = train_case(case, protocol, left, kinds)
    shifted = replace(case, validation=(_series(layout, "calibration", 3, 100.0),))
    again = train_case(shifted, protocol, right, kinds)
    assert fit.fit_sha256 == again.fit_sha256 and fit.monitor_sha256 == again.monitor_sha256
    with execution("cpu", 1):
        for kind in kinds:
            model, before = load(left / kind.value, layout, protocol)
            _, after = load(right / kind.value, layout, protocol)
            assert before.weights == after.weights and before.samples == after.samples
            read = _series(layout, "unseen", 4)
            source = tuple(read.read())
            revised = (
                *source[:160],
                *tuple(replace(row, values=(100.0, -100.0)) for row in source[160:]),
            )
            a = list(model.score(read, attribution=True))

            def read_revised(rows: tuple[Reading, ...] = revised) -> Iterator[Reading]:
                return iter(rows)

            b = list(model.score(Series("edited", read_revised), attribution=True))
            assert [(x.score, x.reason, x.signed) for x in a[:160]] == [
                (x.score, x.reason, x.signed) for x in b[:160]
            ]
            if kind is DetectorId.TCN:
                assert any(item.signed is not None and len(item.signed) == 2 for item in a)
                assert b[-1].reason == "out_of_distribution" and b[-1].score is None
            else:
                assert before.threshold != after.threshold
    incompatible = Layout(layout.profile.model_copy(update={"model_inputs": ("inlet", "outlet")}))
    with pytest.raises(DatasetError, match="incompatible"):
        load(left / "mad", incompatible, protocol)
    metadata = left / "mad" / "artifact.json"
    raw = metadata.read_bytes()
    changed = json.loads(raw)
    changed["dependencies"]["numpy"] = "different"
    metadata.write_text(json.dumps(changed))
    with pytest.raises(DatasetError, match="incompatible"):
        load(left / "mad", layout, protocol)
    metadata.write_bytes(raw)
    weights = left / "mad" / "weights.safetensors"
    weights.write_bytes(weights.read_bytes() + b"x")
    with pytest.raises(DatasetError, match="integrity"):
        load(left / "mad", layout, protocol)


def test_invalid_input_drops_history_and_microsecond_alarms_keep_elapsed_time() -> None:
    layout = _layout()
    engine = CausalWindows(layout)
    rows = list(_series(layout, "fit", 2).read())
    for row in rows[:13]:
        result = engine.update(row)
    assert result.values is not None
    invalid = Reading(14, 13 * SECOND, "normal", (None, 2.0), (1, 0))
    assert engine.update(invalid).reason == "missing_measurement"
    assert engine.update(rows[14]).reason == "warmup"

    policy = frozen_protocol().alarm
    clocks = np.arange(0, 80, 10, dtype=np.int64) * SECOND
    scores = np.asarray([2, 2, 2, 2, 0, 0, 0, 0], dtype=np.float64)
    expected = incidents(Timeline(clocks, scores, 10 * SECOND, 15 * SECOND, SECOND), 1.0, policy)
    machine = IncidentMachine(1.0, policy, 15 * SECOND, SECOND)
    actual: list[Alarm] = []
    for index, (clock, score) in enumerate(zip(clocks, scores, strict=True), 1):
        actual.extend(
            a for a in machine.update(int(clock), index, float(score)) if a.state == "finalized"
        )
    actual.extend(machine.finish())
    assert [(a.start, a.end) for a in actual] == [(a.start, a.end) for a in expected]
    assert actual[0].start == 20 * SECOND


def test_affiliation_matches_reference_and_accounts_for_empty_predictions() -> None:
    truth = [(2.0, 4.0), (9.0, 13.0)]
    bounds = (0.0, 16.0)
    assert affiliation(truth, truth, bounds) == (1.0, 1.0)
    assert affiliation(truth, [], bounds) == (None, 0.0)
    assert affiliation(truth, [(1.0, 3.0), (11.0, 14.0)], bounds) == pytest.approx(
        (0.7968960863697705, 0.9089068825910931)
    )
