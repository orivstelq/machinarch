"""Local operator reviews bound to the exact verified evidence manifest."""

import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from threading import BoundedSemaphore
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response
from fastapi.responses import HTMLResponse
from pydantic import Field

from machinarch.learning.artifacts import SHA
from machinarch.streaming import evidence
from machinarch.streaming.contract import Identity, IncidentRecord
from machinarch.streaming.controller import ServiceError
from machinarch.streaming.registry import Registry
from machinarch.streaming.report import CSP, render_report
from machinarch.telemetry.acquire import DatasetError, Manifest, registry

Disposition = Literal["unreviewed", "investigating", "reviewed"]
Note = Annotated[str, Field(max_length=500)]
Revision = Annotated[int, Field(ge=0, le=2_147_483_647)]
_APP_ID = 0x4D525631
_SCHEMA = (
    "CREATE TABLE reviews(bundle TEXT PRIMARY KEY, manifest TEXT NOT NULL, revision INTEGER "
    "NOT NULL, state TEXT NOT NULL, note TEXT NOT NULL) WITHOUT ROWID"
)
_LOG = (
    "CREATE TABLE triage(bundle TEXT NOT NULL, revision INTEGER NOT NULL, stamp TEXT NOT NULL, "
    "classification TEXT NOT NULL, subsystem TEXT NOT NULL, confidence TEXT NOT NULL, "
    "note TEXT NOT NULL, "
    "PRIMARY KEY(bundle, revision)) WITHOUT ROWID"
)
MAX_REVISIONS = 32
Classification = Literal[
    "under_investigation", "mechanical_fault", "process_upset", "sensor_fault", "false_alarm"
]
Confidence = Literal["low", "medium", "high"]
Subsystem = Annotated[str, Field(max_length=80)]


class ReviewEntry(Manifest):
    revision: Revision
    stamp: str
    classification: Classification
    subsystem: Subsystem
    confidence: Confidence
    note: Note


class ReviewUpdate(Manifest):
    manifest_sha256: SHA
    expected_revision: Revision
    state: Disposition
    note: Note
    classification: Classification | None = None
    subsystem: Subsystem | None = None
    confidence: Confidence | None = None


class SavedReview(Manifest):
    bundle: Identity
    manifest_sha256: SHA
    version: int
    session: Identity
    generation: int
    incident: IncidentRecord
    rows: int
    source_clock: Literal["source_local", "synthetic_utc"]
    revision: Revision = 0
    state: Disposition = "unreviewed"
    note: Note = ""
    classification: Classification = "under_investigation"
    subsystem: Subsystem = ""
    confidence: Confidence = "low"
    history: tuple[ReviewEntry, ...] = ()


class ReviewPage(Manifest):
    total: int
    items: list[SavedReview]
    unavailable: list[Identity]


def _bundle(root: Path, identity: str) -> SavedReview:
    if not re.fullmatch(r"[0-9a-f]{32}", identity):
        raise ServiceError("invalid_bundle", 422)
    path = registry(root / "exports" / identity)
    if not path.is_dir():
        raise ServiceError("bundle_not_found", 404)
    record, digest = evidence.verify_with_digest(path)
    return _snapshot(record, digest)


def _snapshot(record: evidence.Metadata, digest: str) -> SavedReview:
    return SavedReview(
        bundle=record.id,
        manifest_sha256=digest,
        version=record.version,
        session=record.session,
        generation=record.generation,
        incident=record.incident,
        rows=record.rows,
        source_clock=record.source_clock,
    )


def _database(root: Path, *, write: bool) -> sqlite3.Connection | None:
    folder = registry(root / "incident-reviews")
    path = registry(folder / "reviews.sqlite3")
    # SQLite may consult journal sidecars during crash recovery.
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = registry(path.with_name(path.name + suffix))
        if candidate.exists() and (not candidate.is_file() or candidate.stat().st_size > 4 << 20):
            raise DatasetError("invalid review store file")
    if not write and not path.exists():
        return None
    if write:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = "rwc" if write else "ro"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=2, isolation_level=None)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16 << 10)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        schema = db.execute("SELECT type, sql FROM sqlite_schema ORDER BY name LIMIT 3").fetchall()
        if write and app_id == 0 and not schema:
            db.execute(_SCHEMA)
            db.execute(f"PRAGMA application_id={_APP_ID}")
        elif app_id != _APP_ID or schema not in (
            [("table", _SCHEMA)],
            [("table", _SCHEMA), ("table", _LOG)],
        ):
            raise DatasetError("unrecognized review store")
        if write and len(schema) < 2:
            db.execute(_LOG)
        return db
    except BaseException:
        db.close()
        raise


def _stored(db: sqlite3.Connection | None, item: SavedReview) -> SavedReview:
    if db is None:
        return item
    row = db.execute(
        "SELECT manifest, revision, state, note FROM reviews WHERE bundle=?", (item.bundle,)
    ).fetchone()
    if row is None:
        return item
    if row[0] != item.manifest_sha256:
        raise ServiceError("review_evidence_changed", 409)
    history: tuple[ReviewEntry, ...] = ()
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='triage'").fetchone():
        history = tuple(
            ReviewEntry(
                revision=revision,
                stamp=stamp,
                classification=classification,
                subsystem=subsystem,
                confidence=confidence,
                note=note,
            )
            for revision, stamp, classification, subsystem, confidence, note in db.execute(
                "SELECT revision,stamp,classification,subsystem,confidence,note FROM triage "
                "WHERE bundle=? ORDER BY revision LIMIT ?",
                (item.bundle, MAX_REVISIONS + 1),
            )
        )
        if len(history) > MAX_REVISIONS or (history and history[-1].revision != row[1]):
            raise DatasetError("invalid review history")
    triage = (
        history[-1].model_dump(include={"classification", "subsystem", "confidence"})
        if history
        else {}
    )
    return SavedReview.model_validate(
        {
            **item.model_dump(),
            **triage,
            "history": history,
            "revision": row[1],
            "state": row[2],
            "note": row[3],
        }
    )


def review_page(root: Path, offset: int, limit: int) -> ReviewPage:
    folder = registry(root / "exports")
    entries = list(islice(folder.iterdir(), evidence.MAX_EXPORTS + 1)) if folder.exists() else []
    if len(entries) > evidence.MAX_EXPORTS:
        raise ServiceError("review_inventory_limit", 413)
    ids = sorted(p.name for p in entries if re.fullmatch(r"[0-9a-f]{32}", p.name))
    items: list[SavedReview] = []
    unavailable: list[str] = []
    db = _database(root, write=False)
    try:
        for identity in ids[offset : offset + limit]:
            try:
                items.append(_stored(db, _bundle(root, identity)))
            except (DatasetError, ValueError, OSError, ServiceError):
                unavailable.append(identity)
    finally:
        if db is not None:
            db.close()
    return ReviewPage(total=len(ids), items=items, unavailable=unavailable)


def read_review(root: Path, identity: str) -> SavedReview:
    item = _bundle(root, identity)
    db = _database(root, write=False)
    if db is None:
        return item
    with closing(db):
        return _stored(db, item)


def save_review(root: Path, identity: str, change: ReviewUpdate) -> SavedReview:
    item = _bundle(root, identity)
    if change.manifest_sha256 != item.manifest_sha256:
        raise ServiceError("review_evidence_changed", 409)
    db = _database(root, write=True)
    assert db is not None
    with closing(db):
        current = _stored(db, item)
        if current.revision != change.expected_revision:
            raise ServiceError("review_revision_conflict", 409)
        if len(current.history) >= MAX_REVISIONS:
            raise ServiceError("review_history_capacity", 507)
        if (
            not current.revision
            and db.execute("SELECT count(*) FROM reviews").fetchone()[0] >= evidence.MAX_EXPORTS
        ):
            raise ServiceError("review_storage_full", 507)
        entry = ReviewEntry(
            revision=current.revision + 1,
            stamp=datetime.now(UTC).isoformat(),
            classification=change.classification or current.classification,
            subsystem=change.subsystem.strip()
            if change.subsystem is not None
            else current.subsystem,
            confidence=change.confidence or current.confidence,
            note=change.note.strip(),
        )
        updated = SavedReview.model_validate(
            {
                **item.model_dump(),
                "revision": entry.revision,
                "state": change.state,
                "note": change.note.strip(),
                "classification": entry.classification,
                "subsystem": entry.subsystem,
                "confidence": entry.confidence,
                "history": (*current.history, entry),
            }
        )
        db.execute(
            "INSERT INTO reviews VALUES (?,?,?,?,?) ON CONFLICT(bundle) DO UPDATE SET "
            "revision=excluded.revision,state=excluded.state,note=excluded.note",
            (identity, item.manifest_sha256, updated.revision, updated.state, updated.note),
        )
        db.execute(
            "INSERT INTO triage VALUES (?,?,?,?,?,?,?)",
            (
                identity,
                entry.revision,
                entry.stamp,
                entry.classification,
                entry.subsystem,
                entry.confidence,
                entry.note,
            ),
        )
        db.commit()
        return updated


def review_router(stores: Registry) -> APIRouter:
    router = APIRouter(prefix="/api/v1/incident-reviews")
    slots = BoundedSemaphore(2)

    def run[T](operation: Callable[[], T]) -> T:
        if not slots.acquire(blocking=False):
            raise ServiceError("operation_rate_limited", 429)
        try:
            return operation()
        except sqlite3.Error as exc:
            raise ServiceError("review_store_unavailable", 409) from exc
        finally:
            slots.release()

    @router.get("", response_model=ReviewPage)
    def list_reviews(
        response: Response,
        offset: Annotated[int, Query(ge=0, le=32)] = 0,
        limit: Annotated[int, Query(ge=1, le=8)] = 4,
    ) -> ReviewPage:
        response.headers["Cache-Control"] = "no-store"
        return run(lambda: review_page(stores.work_root, offset, limit))

    @router.get("/{bundle}", response_model=SavedReview)
    def get_review(bundle: Identity, response: Response) -> SavedReview:
        response.headers["Cache-Control"] = "no-store"
        return run(lambda: read_review(stores.work_root, bundle))

    @router.post("/{bundle}", response_model=SavedReview)
    def update_review(bundle: Identity, change: ReviewUpdate, response: Response) -> SavedReview:
        response.headers["Cache-Control"] = "no-store"
        return run(lambda: save_review(stores.work_root, bundle, change))

    @router.get("/{bundle}/report", response_class=HTMLResponse)
    def report(bundle: Identity) -> HTMLResponse:
        def load() -> str:
            path = registry(stores.work_root / "exports" / bundle)
            if not path.is_dir():
                raise ServiceError("bundle_not_found", 404)
            record, digest, frames = evidence.verified_frames(path)
            item = _snapshot(record, digest)
            db = _database(stores.work_root, write=False)
            if db is not None:
                with closing(db):
                    item = _stored(db, item)
            return render_report(
                record,
                digest,
                frames,
                {
                    "Revision": item.revision,
                    "Review state": item.state,
                    "Classification": item.classification,
                    "Suspected subsystem": item.subsystem,
                    "Confidence": item.confidence,
                    "Operator note": item.note,
                },
            )

        return HTMLResponse(
            run(load),
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="machinarch-{bundle}.html"',
                "Content-Security-Policy": CSP + "; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
