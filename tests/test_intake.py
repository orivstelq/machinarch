"""Intake rejects conflicting data without moving the event-time boundary."""

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from machinarch.config import ResourceLimits
from machinarch.streaming.api import create_app
from machinarch.streaming.registry import Registry
from machinarch.telemetry.intake import (
    Batch,
    DeviceProfile,
    Flush,
    Intake,
    IntakeError,
    Sample,
    Signal,
)

_CLOCK = 1_700_000_000_000
_DEVICE = "test-compressor"


def profile() -> DeviceProfile:
    return DeviceProfile(
        id=_DEVICE,
        source="synthetic",
        cadence_ms=1000,
        lateness_ms=1500,
        flatline_after=2,
        signals={"tp3": Signal(unit="bar", minimum=0, maximum=20), "comp": Signal(unit="1")},
    )


def sample(offset: int, pressure: float | None = 0.0, comp: float = 0.0) -> Sample:
    return Sample(
        event_id=f"n{offset}",
        event_ms=_CLOCK + offset * 1000,
        values={"tp3": pressure, "comp": comp},
    )


def test_order_dedupe_restart_and_quality(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    store = Intake(root)
    assert not store.list().items and not store.path.exists()
    assert store.register(profile()).revision == 0
    assert store.register(profile()).revision == 0
    receipt = store.append(_DEVICE, Batch(items=[sample(3), sample(1), sample(2)]))
    assert (receipt.accepted, receipt.finalized, receipt.revision) == (3, 1, 1)
    assert store.history(_DEVICE, None, 10).items[0].readings["tp3"].value == 0.0

    resumed = Intake(root)
    receipt = resumed.append(_DEVICE, Batch(items=[sample(1, -0.0), sample(4, None, 2.0)]))
    assert (receipt.repeated, receipt.accepted, receipt.finalized) == (1, 1, 1)
    with pytest.raises(IntakeError, match="event_time_already_finalized"):
        resumed.append(_DEVICE, Batch(items=[sample(7), sample(0)]))
    assert resumed.list().items[0].high_ms == _CLOCK + 4000

    receipt = resumed.append(_DEVICE, Batch(items=[sample(8, 99.0)]))
    assert receipt.finalized == 2
    with pytest.raises(IntakeError, match="intake_revision_changed"):
        resumed.flush(_DEVICE, Flush(expected_revision=0))
    resumed.flush(_DEVICE, Flush(expected_revision=receipt.revision))
    report = resumed.history(_DEVICE, None, 5)
    assert [row.event_id for row in report.items] == ["n1", "n2", "n3", "n4", "n8"]
    assert report.items[1].readings["tp3"].flatline
    assert report.items[3].readings["tp3"].status == "missing"
    assert report.items[3].readings["comp"].status == "invalid_digital"
    assert report.items[-1].readings["tp3"].status == "out_of_range"
    assert report.items[-1].gap_ms == 4000
    assert (report.device.pending, report.device.finalized) == (0, 5)
    assert [r.event_id for r in resumed.history(_DEVICE, _CLOCK + 3000, 1).items] == ["n4"]


def test_foreign_catalog_and_unit_checks(tmp_path: Path) -> None:
    store = Intake(tmp_path.resolve())
    with pytest.raises(ValidationError):
        DeviceProfile(
            id=_DEVICE, source="collector", cadence_ms=1000, signals={"tp3": Signal(unit="kPa")}
        )
    store.path.parent.mkdir(mode=0o700)
    with sqlite3.connect(store.path) as connection:
        connection.execute("CREATE TABLE user_table (payload TEXT)")
    before = store.path.read_bytes()
    with pytest.raises(IntakeError, match="foreign_intake_database"):
        store.register(profile())
    assert store.path.read_bytes() == before


def test_intake_rejects_unprotected_directory(tmp_path: Path) -> None:
    store = Intake(tmp_path.resolve())
    store.path.parent.mkdir(mode=0o777)
    if sys.platform != "win32":
        store.path.parent.chmod(0o777)
    with pytest.raises(IntakeError, match="unsafe_intake_directory"):
        store.register(profile())
    assert not store.path.exists()


def test_intake_rejects_linked_database(tmp_path: Path) -> None:
    store = Intake(tmp_path.resolve())
    store.register(profile())
    link = tmp_path / "linked.sqlite3"
    link.hardlink_to(store.path)
    with pytest.raises(IntakeError, match="unsafe_intake_file"):
        store.list()


def test_duplicate_concurrent_append_is_serialized(tmp_path: Path) -> None:
    store = Intake(tmp_path.resolve())
    store.register(profile())
    batch = Batch(items=[sample(1)])
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = tuple(workers.map(lambda _: store.append(_DEVICE, batch), range(4)))
    assert sum(item.accepted for item in results) == 1
    assert sum(item.repeated for item in results) == 3
    assert {item.revision for item in results} == {1}


def test_authentication_and_duplicate_json_keys(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    app = create_app(
        Registry(root / "data", root / "runs", root / "work"),
        ResourceLimits(max_batch_rows=32, max_workers=1, max_memory_mib=128),
        "test-credential",
    )
    endpoint = "/api/v1/intake/devices"
    auth = {"Authorization": "Bearer test-credential", "X-Machinarch-Intent": "control"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint, headers=auth).json() == {"items": []}
        assert (
            client.post(
                endpoint,
                json=profile().model_dump(),
                headers={"Authorization": auth["Authorization"]},
            ).status_code
            == 403
        )
        raw = profile().model_dump_json().replace('"unit":"bar"', '"unit":"bad","unit":"bar"')
        result = client.post(
            endpoint, content=raw, headers={**auth, "Content-Type": "application/json"}
        )
        assert result.status_code == 422
        assert client.get(endpoint, headers=auth).json() == {"items": []}
        assert client.post(endpoint, json=profile().model_dump(), headers=auth).status_code == 201
        response = client.post(
            endpoint + f"/{_DEVICE}/samples", json={"items": [sample(1).model_dump()]}, headers=auth
        )
        assert response.status_code == 200 and response.json()["accepted"] == 1


def test_process_kill_after_reorder_before_commit(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    store = Intake(root)
    store.register(profile())
    store.append(_DEVICE, Batch(items=[sample(1)]))
    program = """
from pathlib import Path
from time import sleep
import sys
from machinarch.telemetry.intake import Batch, Intake, Sample
write = Intake._finalize
def pause(*args):
    result = write(*args)
    print("written before commit", flush=True)
    sleep(60)
    return result
Intake._finalize = staticmethod(pause)
Intake(Path(sys.argv[1])).append(
    "test-compressor",
    Batch(items=[Sample(event_id="n9", event_ms=1700000009000, values={"tp3": 8.0})]),
)
"""
    with subprocess.Popen(
        [sys.executable, "-c", program, str(root)], stdout=subprocess.PIPE, text=True
    ) as child:
        try:
            assert child.stdout is not None
            lines: Queue[str] = Queue()
            stream = child.stdout
            reader = Thread(target=lambda: lines.put(stream.readline()), daemon=True)
            reader.start()
            assert lines.get(timeout=10).strip() == "written before commit"
        finally:
            child.kill()
        assert child.wait(timeout=10) != 0
    recovered = Intake(root)
    newer = sample(9, 8.0)
    receipt = recovered.append(_DEVICE, Batch(items=[newer]))
    assert (receipt.revision, receipt.accepted, receipt.finalized) == (2, 1, 1)
    final = recovered.flush(_DEVICE, Flush(expected_revision=2))
    assert final.finalized == 1
    assert [row.event_id for row in recovered.history(_DEVICE, None, 2).items] == ["n1", "n9"]


def test_dense_context_keeps_confirmation_and_only_finalized_samples(tmp_path: Path) -> None:
    store = Intake(tmp_path.resolve())
    store.register(profile())
    for start in range(0, 256, 16):
        store.append(_DEVICE, Batch(items=[sample(i) for i in reversed(range(start, start + 16))]))
    anchor = _CLOCK + 180000
    assert store.history(_DEVICE, _CLOCK, 128).items[-1].event_ms < anchor
    page = store.history(_DEVICE, _CLOCK, 128, around_ms=anchor)
    assert [x.event_id for x in page.items] == [f"n{i}" for i in range(116, 244)]
    assert store.history(_DEVICE, None, 1, around_ms=anchor).items[0].event_id == "n180"
    assert [x.event_id for x in store.history(_DEVICE, anchor - 1, 3, around_ms=anchor).items] == [
        "n180",
        "n181",
        "n182",
    ]
    assert store.history(_DEVICE, None, 2, around_ms=_CLOCK + 254000).items[-1].event_id == "n253"
    with pytest.raises(IntakeError, match="invalid_history_interval"):
        store.history(_DEVICE, anchor, 2, around_ms=anchor)
    with pytest.raises(IntakeError, match="invalid_history_limit"):
        store.history(_DEVICE, None, 129)


def test_watermark_can_advance_without_finalizing_a_row(tmp_path: Path) -> None:
    store = Intake(tmp_path.resolve())
    store.register(profile())
    first = store.append(_DEVICE, Batch(items=[sample(3)]))
    assert first.watermark_ms == _CLOCK + 1500 and first.finalized == 0
    resumed = Intake(tmp_path.resolve())
    second = resumed.append(_DEVICE, Batch(items=[sample(2), sample(5)]))
    assert second.finalized == 2
    resumed.flush(_DEVICE, Flush(expected_revision=second.revision))
    assert [row.event_id for row in store.history(_DEVICE, None, 10).items] == ["n2", "n3", "n5"]
