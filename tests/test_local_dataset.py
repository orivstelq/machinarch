"""Exercise equipment onboarding through the actual CLI and local artifact readers."""

import csv
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from machinarch.cli import app
from machinarch.config import ResourceLimits
from machinarch.telemetry.acquire import DatasetError
from machinarch.telemetry.local import import_local, query_local, verify_local
from machinarch.telemetry.profile import ClockPolicy, EquipmentProfile, Preset, preset_profile

START = "2026-01-01T00:00:00Z"
END = "2026-01-01T00:00:09Z"
HEADER = ("time", "Feed pressure", "Suction pressure", "Vibration", "Running")
ROWS = (
    (START, "20", "5", "0", "0"),
    ("2026-01-01T00:00:01Z", "20", "5", "0", "1"),
    ("2026-01-01T00:00:01Z", "22", "5", "0", "1"),
    ("2026-01-01T00:00:01Z", "20", "5", "0", "1"),
    ("2026-01-01T00:00:08Z", "19", None, "100", "2"),
    ("2026-01-01T00:00:04Z", "20", "5", "bad", "1"),
)


@pytest.fixture
def pump() -> EquipmentProfile:
    return EquipmentProfile.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "equipment_id": "bench.pump",
                "display_name": "Bench pump",
                "clock": {"column": "time", "basis": "offset"},
                "cadence_s": 1,
                "gap_factor": 1.5,
                "flatline_after": 2,
                "channels": [
                    {
                        "name": "feed",
                        "column": HEADER[1],
                        "unit": "bar",
                        "subsystem": "hydraulic",
                        "kind": "analog",
                    },
                    {
                        "name": "suction",
                        "column": HEADER[2],
                        "unit": "bar",
                        "subsystem": "hydraulic",
                        "kind": "analog",
                    },
                    {
                        "name": "vibration",
                        "column": HEADER[3],
                        "unit": "mm/s",
                        "subsystem": "drive",
                        "kind": "analog",
                        "physical_range": {
                            "minimum": 0,
                            "maximum": 50,
                            "rationale": "Fixture range",
                        },
                    },
                    {
                        "name": "running",
                        "column": HEADER[4],
                        "unit": "1",
                        "subsystem": "drive",
                        "kind": "digital",
                    },
                ],
                "derived": [
                    {
                        "name": "head",
                        "unit": "bar",
                        "subsystem": "hydraulic",
                        "left": "feed",
                        "right": "suction",
                    }
                ],
                "regimes": [
                    {"name": "running", "bounds": [{"channel": "running", "minimum": 1}]},
                    {"name": "stopped", "bounds": [{"channel": "running", "maximum": 0}]},
                ],
                "model_inputs": ["head", "vibration", "running"],
            }
        )
    )


def write_csv(path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADER)
        writer.writerows(ROWS)


def test_cli_csv_and_parquet_onboarding(tmp_path: Path, pump: EquipmentProfile) -> None:
    import polars as pl

    csv_path, parquet_path, profile_path = (
        tmp_path / name for name in ("p.csv", "p.parquet", "p.json")
    )
    write_csv(csv_path)
    pl.DataFrame(ROWS, schema=list(HEADER), orient="row").write_parquet(parquet_path)
    original = csv_path.read_bytes()
    profile_path.write_text(pump.model_dump_json(), encoding="utf-8")
    invoke = CliRunner().invoke
    data_dir = str(tmp_path / "data")
    for kind, source in (("csv", csv_path), ("parquet", parquet_path)):
        result = invoke(
            app,
            [
                "dataset",
                "import",
                kind,
                str(source),
                "--profile",
                str(profile_path),
                "--origin",
                "Synthetic pump fixture",
                "--data-dir",
                data_dir,
            ],
        )
        assert result.exit_code == 0, result.output
        checked = invoke(app, ["dataset", "verify-local", kind, "--data-dir", data_dir])
        assert checked.exit_code == 0, checked.output
        assert json.loads(checked.output)["rows"] == len(ROWS)
    limits = ResourceLimits(max_batch_rows=2, max_memory_mib=256, max_workers=1)
    root = Path(data_dir)
    csv_set = verify_local(root, "csv", limits)
    parquet_set = verify_local(root, "parquet", limits)
    assert csv_set.logical_sha256 == parquet_set.logical_sha256
    assert csv_path.read_bytes() == original == (root / "local/csv/source.csv").read_bytes()
    assert csv_set.summary.gaps == 2
    assert csv_set.summary.regressions == 1
    assert csv_set.summary.duplicates == 2
    assert csv_set.summary.conflicting_duplicates == 1
    result = invoke(
        app,
        ["dataset", "query-local", "csv", "--start", START, "--end", END, "--data-dir", data_dir],
    )
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.output.splitlines()]
    assert [item["source_row"] for item in rows] == [1, 2, 3, 4, 6, 5]
    assert [item["regime"] for item in rows] == [
        "stopped",
        "transition",
        "unknown",
        "unknown",
        "running",
        "unknown",
    ]
    assert rows[0]["values"]["vibration"] == 0
    assert rows[1]["flatline_mask"] != 0
    assert rows[4]["clock_regression"] and rows[4]["gap_us"] == 3_000_000
    assert rows[4]["quality"]["vibration"] == 2
    assert rows[5]["quality"] == {"feed": 0, "suction": 1, "vibration": 5, "running": 4, "head": 1}
    assert rows[5]["values"]["head"] is None
    split = import_local(root, "split", csv_path, pump, limits, origin="fixture")
    assert len(split.parts) == 3
    assert split.logical_sha256 == csv_set.logical_sha256
    assert len(list(query_local(root, "split", limits, START, END, 2))) == 2


def test_failed_imports_and_integrity(tmp_path: Path, pump: EquipmentProfile) -> None:
    source = tmp_path / "p.csv"
    write_csv(source)
    limits = ResourceLimits(max_batch_rows=2, max_memory_mib=256, max_workers=1)
    for field, reason in (("missing_policy", "missing measurements"), ("gap_policy", "clock gap")):
        profile = pump.model_copy(update={field: "reject"})
        with pytest.raises(DatasetError, match=reason):
            import_local(tmp_path, "pump", source, profile, limits, origin="fixture")
        assert list((tmp_path / "local").iterdir()) == []
    with pytest.raises(ValueError, match="string_pattern_mismatch"):
        import_local(tmp_path, "../pump", source, pump, limits, origin="fixture")
    import_local(tmp_path, "pump", source, pump, limits, origin="fixture")
    with pytest.raises(DatasetError, match="already exists"):
        import_local(tmp_path, "pump", source, pump, limits, origin="fixture")
    (tmp_path / "local/pump/part-00001.parquet").write_bytes(b"changed")
    with pytest.raises(DatasetError, match="part integrity"):
        verify_local(tmp_path, "pump", limits)


def test_profile_contract_and_presets(pump: EquipmentProfile) -> None:
    profile = pump.model_dump(mode="json")
    profile["model_inputs"] = ["missing"]
    with pytest.raises(ValueError, match="registered signals"):
        EquipmentProfile.model_validate_json(json.dumps(profile))
    profile = pump.model_dump(mode="json")
    profile["derived"][0]["unit"] = "A"
    with pytest.raises(ValueError, match="analog inputs in its unit"):
        EquipmentProfile.model_validate_json(json.dumps(profile))
    assert len(preset_profile(Preset.METROPT3).channels) == 15
    synthetic = preset_profile(Preset.SYNTHETIC)
    assert synthetic.clock.basis == "offset" and len(synthetic.model_inputs) == 9


def test_microsecond_coordinates_and_clock_boundaries() -> None:
    offset = ClockPolicy(column="time", basis="offset")
    assert offset.coordinate("2026-01-01T01:00:00.000001+01:00") - offset.coordinate(START) == 1
    with pytest.raises(ValueError, match="explicit offset"):
        offset.coordinate("2026-01-01T00:00:00-00:00")
    civil = ClockPolicy(column="time", basis="civil")
    assert civil.coordinate("2026-01-01 00:00:00") == offset.coordinate(START)
    with pytest.raises(DatasetError, match="without an offset"):
        civil.coordinate(START)
    try:
        zoned = ClockPolicy(column="time", basis="zoned", timezone="America/New_York")
    except ValueError:
        pytest.skip("IANA timezone database unavailable")
    with pytest.raises(DatasetError, match="ambiguous"):
        zoned.coordinate("2026-11-01T01:30:00.000001")
    with pytest.raises(DatasetError, match="nonexistent"):
        zoned.coordinate("2026-03-08T02:30:00")
    early = zoned.model_copy(update={"ambiguity": "earlier"})
    late = zoned.model_copy(update={"ambiguity": "later"})
    timestamp = datetime(2026, 11, 1, 1, 30, 0, 1).isoformat()
    assert late.coordinate(timestamp) - early.coordinate(timestamp) == 3_600_000_000


def test_native_parquet_clock_and_digital_types(tmp_path: Path, pump: EquipmentProfile) -> None:
    import polars as pl

    source = tmp_path / "native.parquet"
    data = pl.DataFrame(
        {
            "time": [datetime(2026, 1, 1, microsecond=1, tzinfo=UTC)],
            "Feed pressure": [20],
            "Suction pressure": [5.0],
            "Vibration": [0.0],
            "Running": [True],
        }
    )
    data.write_parquet(source)
    limits = ResourceLimits(max_batch_rows=2, max_memory_mib=256, max_workers=1)
    import_local(tmp_path, "native", source, pump, limits, origin="fixture")
    [row] = query_local(tmp_path, "native", limits, START, END)
    assert row["clock_us"] == pump.clock.coordinate(START) + 1
    assert row["values"] == {
        "feed": 20.0,
        "suction": 5.0,
        "vibration": 0.0,
        "running": 1.0,
        "head": 15.0,
    }
    data.with_columns(pl.col("time").cast(pl.Datetime("ns", time_zone="UTC"))).write_parquet(source)
    with pytest.raises(DatasetError, match="up to microsecond precision"):
        import_local(tmp_path, "nanosecond", source, pump, limits, origin="fixture")
