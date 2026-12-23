"""Offline controls for replay interval evidence using seeded, model-local telemetry."""

import hashlib
import json
import shutil
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_streaming import loaded as loaded
from test_streaming import model_states as model_states

from machinarch.config import load_config
from machinarch.learning.features import Observation
from machinarch.learning.pipeline import Data
from machinarch.learning.protocol import Partition
from machinarch.streaming.api import create_app
from machinarch.streaming.controller import OpenSession, Session
from machinarch.streaming.evidence import ReplayMetadata, export, verify, verify_with_digest
from machinarch.streaming.registry import Loaded, Registry
from machinarch.telemetry.acquire import DatasetError


def run_export(root: Path, sample: Loaded) -> tuple[ReplayMetadata, Path]:
    with ThreadPoolExecutor(max_workers=1) as worker:
        session = Session(sample, OpenSession("synthetic"), None, worker, Event())
        try:
            for _ in range(181):
                assert session.playback.advance() is not None
            alarm = next(iter(session.playback.incidents.values()))
            item = export(root, session, alarm, session.generation, 181)
        finally:
            session.playback.cursor.close()
    assert item.rows > 2
    bundle = root / "exports" / item.id
    assert verify(bundle) == item
    return item, bundle


def test_export_keeps_acquisition_ordinals_in_replay_order(
    tmp_path: Path, loaded: Loaded, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Data.partition

    def spaced(self: Data, phase: Partition) -> Iterator[Observation]:
        for observation in original(self, phase):
            yield replace(observation, source_row=2 * observation.source_row)

    monkeypatch.setattr(Data, "partition", spaced)
    item, bundle = run_export(tmp_path, loaded)
    assert item.incident.last_row - item.incident.first_row > item.rows - 1
    rows = [json.loads(line) for line in (bundle / "telemetry.jsonl").read_bytes().splitlines()]
    assert [row["position"] for row in rows] == list(
        range(item.first_position, item.last_position + 1)
    )
    assert rows[0]["source_row"] == item.incident.first_row
    assert rows[-1]["source_row"] == item.incident.last_row
    assert verify_with_digest(bundle) == (
        item,
        hashlib.sha256((bundle / "manifest.json").read_bytes()).hexdigest(),
    )


def refresh(bundle: Path, legacy: bool = False) -> None:
    path = bundle / "manifest.json"
    inventory = json.loads(path.read_text())
    if legacy:
        inventory["version"] = 1
    for name in inventory["files"]:
        raw = (bundle / name).read_bytes()
        inventory["files"][name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    path.write_text(json.dumps(inventory))


def test_printable_report_auth_escape_and_legacy(tmp_path: Path, loaded: Loaded) -> None:
    item, bundle = run_export(tmp_path, loaded)
    app = create_app(
        Registry(tmp_path / "data", tmp_path / "runs", tmp_path),
        load_config(Path("machinarch.toml")).resources,
        "local",
    )
    auth = {"Authorization": "Bearer local", "X-Machinarch-Intent": "control"}
    endpoint = f"/api/v1/incident-reviews/{item.id}"
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get(endpoint + "/report").status_code == 401
        assert (
            client.get(
                endpoint + "/report", headers={**auth, "Origin": "https://example.com"}
            ).status_code
            == 403
        )
        review = client.get(endpoint, headers=auth).json()
        assert (
            client.post(
                endpoint,
                headers=auth,
                json={
                    "state": "reviewed",
                    "note": "<script>example</script>",
                    "expected_revision": 0,
                    "manifest_sha256": review["manifest_sha256"],
                },
            ).status_code
            == 200
        )
        report = client.get(endpoint + "/report", headers=auth)
        assert report.status_code == 200 and report.headers["cache-control"] == "no-store"
        assert "attachment" in report.headers["content-disposition"]
        assert (
            "&lt;script&gt;example&lt;/script&gt;" in report.text and "<script>" not in report.text
        )
        assert "Annotated fault onset" in report.text and review["manifest_sha256"] in report.text
        info = bundle / "incident.json"
        legacy = json.loads(info.read_text())
        legacy["version"] = 1
        del legacy["first_position"], legacy["last_position"]
        info.write_text(json.dumps(legacy))
        refresh(bundle, legacy=True)
        # A different verified manifest must not inherit the previous review.
        assert client.get(endpoint + "/report", headers=auth).status_code == 409
        (tmp_path / "incident-reviews" / "reviews.sqlite3").unlink()
        assert client.get(endpoint + "/report", headers=auth).status_code == 200
        info.write_text("{}")
        assert client.get(endpoint + "/report", headers=auth).status_code == 409


def test_rehashed_incomplete_or_inconsistent_evidence(tmp_path: Path, loaded: Loaded) -> None:
    _, original = run_export(tmp_path, loaded)
    for kind in (
        "missing-first",
        "missing-middle",
        "model",
        "detector",
        "clock",
        "quality",
        "duplicate",
        "legacy",
    ):
        bundle = tmp_path / kind / original.name
        shutil.copytree(original, bundle)
        path, metadata = bundle / "telemetry.jsonl", bundle / "incident.json"
        rows: list[dict[str, Any]] = [json.loads(line) for line in path.read_bytes().splitlines()]
        details = json.loads(metadata.read_bytes())
        if kind in ("missing-first", "missing-middle"):
            del rows[0 if kind == "missing-first" else 1]
            details["rows"] -= 1
        elif kind == "model":
            rows[0]["model_artifact_sha256"] = "f" * 64
        elif kind == "detector":
            rows[0]["detector"] = "another"
        elif kind == "clock":
            rows[0]["source_timestamp"] = "2000-01-01T00:00:00+00:00"
        elif kind == "quality":
            rows[0]["quality_codes"]["tp2"] = 1
        elif kind == "legacy":
            details["version"] = 1
            del details["first_position"], details["last_position"]
        raw = "".join(json.dumps(row) + "\n" for row in rows)
        if kind == "duplicate":
            raw = '{"position":0,' + raw[1:]
        path.write_text(raw)
        metadata.write_text(json.dumps(details))
        refresh(bundle, legacy=kind == "legacy")
        if kind == "legacy":
            assert verify(bundle).version == 1
        else:
            with pytest.raises(DatasetError):
                verify(bundle)
