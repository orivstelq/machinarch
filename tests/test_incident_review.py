"""Bounded local review persistence, independent of a live replay session."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from machinarch.streaming import evidence, review
from machinarch.streaming.contract import IncidentRecord
from machinarch.streaming.controller import ServiceError
from machinarch.telemetry.acquire import DatasetError

BUNDLE = "b" * 32
DIGEST = "a" * 64


def snapshot(identity: str, digest: str = DIGEST) -> review.SavedReview:
    return review.SavedReview(
        bundle=identity,
        manifest_sha256=digest,
        version=1,
        session="1" * 32,
        generation=2,
        incident=IncidentRecord(
            id=1, state="finalized", start=100, end=105, segment=1, first_row=50, last_row=51
        ),
        rows=2,
        source_clock="synthetic_utc",
    )


def change(revision: int, note: str, digest: str = DIGEST) -> review.ReviewUpdate:
    return review.ReviewUpdate(
        expected_revision=revision, note=note, state="investigating", manifest_sha256=digest
    )


def test_compare_and_set_across_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(review, "_bundle", lambda _r, i: snapshot(i))
    assert review.read_review(tmp_path, BUNDLE).revision == 0
    assert not (tmp_path / "incident-reviews").exists()
    gate = Barrier(2)

    def writer(note: str) -> str:
        gate.wait(timeout=5)
        try:
            return review.save_review(tmp_path, BUNDLE, change(0, note)).note
        except ServiceError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(writer, ("alpha", "beta")))
    assert results.count("review_revision_conflict") == 1
    current = review.read_review(tmp_path, BUNDLE)
    assert current.revision == 1 and current.note in results
    assert review.save_review(tmp_path, BUNDLE, change(1, " next ")).note == "next"
    with pytest.raises(ServiceError, match="review_evidence_changed"):
        review.save_review(tmp_path, BUNDLE, change(2, "stale", "f" * 64))
    monkeypatch.setattr(review, "_bundle", lambda _r, i: snapshot(i, "d" * 64))
    with pytest.raises(ServiceError, match="review_evidence_changed"):
        review.read_review(tmp_path, BUNDLE)
    with pytest.raises(ServiceError, match="review_evidence_changed"):
        review.save_review(tmp_path, BUNDLE, change(2, "replacement", "d" * 64))


def test_page_boundaries_and_bad_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    ids = [f"{n:032x}" for n in range(3)]
    for identity in ids:
        (root / identity).mkdir()

    def inspect(_root: Path, identity: str) -> review.SavedReview:
        if identity == ids[0]:
            raise DatasetError("damaged evidence")
        return snapshot(identity)

    monkeypatch.setattr(review, "_bundle", inspect)
    batch = review.review_page(tmp_path, 0, 2)
    assert batch.total == 3 and batch.unavailable == ids[:1]
    assert [r.bundle for r in batch.items] == ids[1:2]
    assert review.review_page(tmp_path, 2, 2).items[0].bundle == ids[2]


def test_foreign_store_and_quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review, "_bundle", lambda _r, i: snapshot(i))
    monkeypatch.setattr(evidence, "MAX_EXPORTS", 1)
    review.save_review(tmp_path, BUNDLE, change(0, "one"))
    with pytest.raises(ServiceError, match="review_storage_full"):
        review.save_review(tmp_path, "f" * 32, change(0, "two"))
    assert review.read_review(tmp_path, BUNDLE).note == "one"

    path = tmp_path / "incident-reviews" / "reviews.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA application_id=777")
    prior = path.read_bytes()
    with pytest.raises(DatasetError, match="unrecognized review store"):
        review.save_review(tmp_path, BUNDLE, change(1, "overwritten"))
    assert path.read_bytes() == prior


def test_structured_revision_migrates_legacy_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(review, "_bundle", lambda _r, i: snapshot(i))
    folder = tmp_path / "incident-reviews"
    folder.mkdir()
    with sqlite3.connect(folder / "reviews.sqlite3") as db:
        db.execute(f"PRAGMA application_id={review._APP_ID}")
        db.execute(review._SCHEMA)
        db.execute("INSERT INTO reviews VALUES (?,?,?,?,?)", (BUNDLE, DIGEST, 4, "reviewed", "old"))

    previous = review.read_review(tmp_path, BUNDLE)
    assert (previous.revision, previous.note, previous.history) == (4, "old", ())
    update = review.ReviewUpdate(
        expected_revision=4,
        manifest_sha256=DIGEST,
        state="reviewed",
        note="Intermittent measurement",
        classification="sensor_fault",
        subsystem=" Pressure ",
        confidence="high",
    )
    saved = review.save_review(tmp_path, BUNDLE, update)
    assert saved == review.read_review(tmp_path, BUNDLE)
    assert saved.history[0].revision == 5
    assert saved.history[0].stamp.endswith("+00:00")
    assert (saved.classification, saved.subsystem, saved.confidence) == (
        "sensor_fault",
        "Pressure",
        "high",
    )
