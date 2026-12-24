"""Bounded, atomically published evidence bundles with strict inventory checks."""

import hashlib
import json
import platform
from dataclasses import asdict
from datetime import UTC, datetime
from importlib.metadata import version
from io import BytesIO
from itertools import islice
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, JsonValue, TypeAdapter

from machinarch.config import ResourceLimits
from machinarch.learning.artifacts import SHA, Commit
from machinarch.learning.protocol import PROTOCOL_SHA256, AlarmPolicy
from machinarch.neural.protocol import EXPERIMENT_SHA256
from machinarch.streaming.alarms import Alarm
from machinarch.streaming.contract import Identity, IncidentRecord, TelemetryFrame
from machinarch.streaming.controller import SEEK_DEADLINE, ServiceError, Session
from machinarch.streaming.engine import MAX_REPLAY_ROWS, Cursor
from machinarch.telemetry.acquire import (
    DatasetError,
    FileDigest,
    Manifest,
    hash_file,
    registry,
    regular_file,
    staging,
    write_manifest,
)
from machinarch.telemetry.metropt import CHANNEL_NAMES, CHANNELS, Quality, clock_seconds
from machinarch.telemetry.synthetic import Scenario

MAX_ROWS = 512
MAX_EXPORT_BYTES = 1024 * 1024
METADATA_BYTES = 64 * 1024
MAX_EXPORTS = 32
FILES = {"incident.json", "telemetry.jsonl", "VERIFY.txt"}
Row = TypeAdapter(dict[str, JsonValue])


class EvidenceMetadata(Manifest):
    id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    session: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    generation: Annotated[int, Field(ge=1)]
    incident: IncidentRecord
    rows: Annotated[int, Field(ge=1, le=MAX_ROWS)]
    source_clock: Literal["source_local", "synthetic_utc"]
    provenance: dict[str, JsonValue]
    model_hashes: Annotated[dict[str, FileDigest], Field(max_length=12)]
    protocol_sha256: SHA
    configuration_sha256: SHA
    configuration: dict[str, JsonValue]
    annotation_assumption: str | None
    environment: dict[str, str]
    model_commit: Commit


class HistoricalMetadata(EvidenceMetadata):
    version: Literal[1] = 1


class ReplayMetadata(EvidenceMetadata):
    version: Literal[2] = 2
    first_position: Annotated[int, Field(ge=1, le=MAX_REPLAY_ROWS)]
    last_position: Annotated[int, Field(ge=1, le=MAX_REPLAY_ROWS)]


Metadata = HistoricalMetadata | ReplayMetadata


class Configuration(Manifest):
    dataset: Literal["metropt3", "synthetic"]
    dataset_sha256: SHA
    partition: Literal["train", "validation", "test"]
    threshold: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    alarm_policy: AlarmPolicy
    resources: ResourceLimits
    cadence_seconds: Annotated[int, Field(ge=1)]
    device: Literal["cpu", "mps"]
    detector: Literal["mad", "ewma", "pca", "isolation-forest", "tcn-autoencoder"]
    run: Identity
    run_manifest: FileDigest
    scenario: Scenario | None


class Inventory(Manifest):
    version: Literal[1, 2] = 1
    files: Annotated[dict[str, FileDigest], Field(min_length=3, max_length=3)]


def _read(path: Path, limit: int) -> bytes:
    with regular_file(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise DatasetError("evidence file exceeds byte limit")
    return raw


def _json_object(raw: bytes) -> dict[str, JsonValue]:
    def unique(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise DatasetError("ambiguous JSON object in evidence")
        return result

    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        # Reject infinities (including overflowed exponents) and escaped lone surrogates.
        json.dumps(obj, allow_nan=False, ensure_ascii=False).encode("utf-8")
        return Row.validate_python(obj)
    except (ValueError, RecursionError) as exc:
        raise DatasetError("invalid or ambiguous evidence JSON") from exc


def verify(path: Path) -> Metadata:
    return verify_with_digest(path)[0]


def verify_with_digest(path: Path) -> tuple[Metadata, str]:
    """Return the exact digest of the manifest that identified the verified bytes."""
    metadata, digest, _ = verified_frames(path)
    return metadata, digest


def verified_frames(path: Path) -> tuple[Metadata, str, list[TelemetryFrame]]:
    return _verify(registry(path), path.name)


def _verify(folder: Path, identity: str) -> tuple[Metadata, str, list[TelemetryFrame]]:
    manifest = _read(folder / "manifest.json", METADATA_BYTES)
    inventory_fields = _json_object(manifest)
    if type(inventory_fields.get("version", 1)) is not int:
        raise DatasetError("invalid evidence manifest version")
    inventory = Inventory.model_validate(inventory_fields)
    if set(inventory.files) != FILES or {
        item.name for item in islice(folder.iterdir(), 5)
    } != FILES | {"manifest.json"}:
        raise DatasetError("unexpected evidence bundle inventory")
    if (
        sum(item.bytes for item in inventory.files.values()) > MAX_EXPORT_BYTES - METADATA_BYTES
        or inventory.files["incident.json"].bytes > METADATA_BYTES
    ):
        raise DatasetError("evidence bundle exceeds byte limit")
    contents = {}
    for name, expected in inventory.files.items():
        raw = _read(folder / name, expected.bytes)
        if len(raw) != expected.bytes or hashlib.sha256(raw).hexdigest() != expected.sha256:
            raise DatasetError("evidence integrity mismatch")
        contents[name] = raw
    fields = _json_object(contents["incident.json"])
    result: Metadata = (
        ReplayMetadata.model_validate(fields)
        if inventory.version == 2
        else HistoricalMetadata.model_validate(fields)
    )
    if (
        result.id != identity
        or type(fields.get("version", 1)) is not int
        or fields.get("version", 1) != inventory.version
        or hashlib.sha256(_configuration_bytes(result.configuration)).hexdigest()
        != result.configuration_sha256
    ):
        raise DatasetError("evidence identity or configuration hash mismatch")
    config = None
    if isinstance(result, ReplayMetadata):
        config = Configuration.model_validate_json(_configuration_bytes(result.configuration))
        _check_replay(result, config)
    previous: TelemetryFrame | None = None
    frames: list[TelemetryFrame] = []
    count = 0
    for line in BytesIO(contents["telemetry.jsonl"]):
        count += 1
        if count > result.rows or len(line) > 12 * 1024:
            raise DatasetError("evidence row limit exceeded")
        raw_row = _json_object(line)
        if "sequence" in raw_row:
            raise DatasetError("unexpected delivery sequence in evidence")
        item = TelemetryFrame.model_validate_json(json.dumps({**raw_row, "sequence": 0}))
        if (
            item.session_id != result.session
            or item.generation != result.generation
            or item.clock_basis != result.source_clock
            or item.position <= (previous.position if previous else 0)
            or not result.incident.start <= item.clock_s <= result.incident.end
            or item.model_run != result.configuration.get("run")
            or item.threshold != result.configuration.get("threshold")
            or (item.score is None) != (item.score_unavailable_reason is not None)
        ):
            raise DatasetError("evidence row identity, order or validity mismatch")
        if isinstance(result, ReplayMetadata) and config is not None:
            _check_frame(result, config, item, previous, count)
        elif not result.incident.first_row <= item.source_row <= result.incident.last_row:
            raise DatasetError("historical evidence source ordinal outside recorded interval")
        previous = item
        frames.append(item)
    if count != result.rows:
        raise DatasetError("evidence row count mismatch")
    return result, hashlib.sha256(manifest).hexdigest(), frames


def _check_replay(meta: ReplayMetadata, config: Configuration) -> None:
    alarm = meta.incident
    if (
        meta.rows != meta.last_position - meta.first_position + 1
        or min(alarm.id, alarm.segment, alarm.first_row, alarm.last_row) < 1
        or alarm.start > alarm.end
        or meta.source_clock
        != ("source_local" if config.dataset == "metropt3" else "synthetic_utc")
        or (config.scenario is not None and config.dataset != "synthetic")
        or meta.provenance.get("dataset") != config.dataset
        or (config.dataset == "synthetic" and config.dataset_sha256 != PROTOCOL_SHA256)
        or (config.detector != "tcn-autoencoder" and config.device != "cpu")
        or (
            set(meta.model_hashes) != {"metadata", "weights"}
            if config.detector == "tcn-autoencoder"
            else "model.json" not in meta.model_hashes or "metadata" in meta.model_hashes
        )
        or meta.protocol_sha256
        != (EXPERIMENT_SHA256 if config.detector == "tcn-autoencoder" else PROTOCOL_SHA256)
    ):
        raise DatasetError("inconsistent evidence replay or model identity")


def _check_frame(
    meta: ReplayMetadata,
    config: Configuration,
    row: TelemetryFrame,
    previous: TelemetryFrame | None,
    count: int,
) -> None:
    alarm = meta.incident
    model = meta.model_hashes["metadata" if config.detector == "tcn-autoencoder" else "model.json"]
    if meta.source_clock == "source_local":
        seconds = clock_seconds(row.source_timestamp)
    else:
        stamp = datetime.fromisoformat(row.source_timestamp)
        if stamp.tzinfo is None or stamp.utcoffset() != UTC.utcoffset(None) or stamp.microsecond:
            raise DatasetError("invalid UTC source timestamp in evidence")
        seconds = int(stamp.timestamp())
    if (
        seconds != row.clock_s
        or row.source_row < 1
        or row.position != meta.first_position + count - 1
        or row.detector != config.detector
        or row.model_artifact_sha256 != model.sha256
        or row.score is None
        or row.incident_state not in ("confirmed", "closing")
        or (count in (1, meta.rows) and row.incident_state != "confirmed")
        or (count == 1 and row.score <= config.threshold)
        or (
            count == meta.rows
            and row.score < config.threshold * config.alarm_policy.hysteresis_ratio
        )
        or (count == 1 and (row.clock_s, row.source_row) != (alarm.start, alarm.first_row))
        or (count == meta.rows and (row.clock_s, row.source_row) != (alarm.end, alarm.last_row))
        or (
            previous is not None
            and (
                row.clock_s <= previous.clock_s
                or row.delta_seconds != row.clock_s - previous.clock_s
                or row.gap
            )
        )
    ):
        raise DatasetError("evidence replay position, clock, endpoint or model mismatch")
    expected_channels = (
        CHANNEL_NAMES if config.dataset == "metropt3" or config.scenario else CHANNEL_NAMES[:9]
    )
    if (
        set(row.measurements) != set(expected_channels)
        or row.quality_codes.keys() != row.measurements.keys()
    ):
        raise DatasetError("evidence channel inventory mismatch")
    for channel in CHANNELS[: len(expected_channels)]:
        value = row.measurements[channel.name]
        quality = Quality(row.quality_codes[channel.name])
        if (value is not None) != (quality == Quality.VALID) or (
            value is not None and channel.kind == "digital" and value not in (0, 1)
        ):
            raise DatasetError("evidence measurement and validity disagree")


def _configuration_bytes(settings: dict[str, JsonValue]) -> bytes:
    return json.dumps(settings, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def export(
    root: Path,
    session: Session,
    alarm: Alarm,
    generation: int,
    horizon: int,
) -> ReplayMetadata:
    started = perf_counter()
    folder = registry(root / "exports")
    if folder.exists() and len(list(islice(folder.iterdir(), MAX_EXPORTS))) >= MAX_EXPORTS:
        raise ServiceError("export_storage_exhausted", 507)
    identity = uuid4().hex
    # Start strictly before the first matching source clock, including scenarios
    # with duplicate or regressing clocks.
    point = session.checkpoints.nearest(0, alarm.start)
    cursor = Cursor(
        session.loaded,
        session.spec.partition,
        session.spec.scenario,
        state=point.cursor if point else None,
    )
    loaded = session.loaded
    source: Literal["source_local", "synthetic_utc"] = (
        "source_local" if loaded.data.dataset == "metropt3" else "synthetic_utc"
    )
    provenance = (
        loaded.data.provenance.model_dump(mode="json")
        if loaded.data.provenance is not None
        else {
            "dataset": "synthetic",
            "classification": "sensor_or_acquisition_corruption"
            if session.spec.scenario
            else "synthetic_industrial_process",
        }
    )
    settings = Row.validate_python(
        {
            "dataset": loaded.data.dataset,
            "dataset_sha256": loaded.data.identity,
            "partition": session.spec.partition,
            "threshold": loaded.threshold,
            "alarm_policy": loaded.policy.model_dump(mode="json"),
            "resources": loaded.data.limits.model_dump(mode="json"),
            "cadence_seconds": loaded.cadence,
            "device": session.spec.device,
            "detector": loaded.model.kind.value,
            "run": loaded.run,
            "run_manifest": loaded.run_digest.model_dump(mode="json"),
            "scenario": session.spec.scenario.model_dump(mode="json")
            if session.spec.scenario
            else None,
        }
    )
    if loaded.data.provenance is not None:
        provenance["citation"] = (
            "Narjes Davari, Bruno Veloso, Rita Ribeiro and Joao Gama. MetroPT-3 Dataset. "
            "UCI Machine Learning Repository. DOI 10.24432/C5VW3R."
        )
        provenance["license_url"] = "https://creativecommons.org/licenses/by/4.0/"
    rows = 0
    first_position = last_position = 0
    try:
        with staging(folder / identity) as stage:
            path = stage / "telemetry.jsonl"
            written = 0
            with path.open("wb") as stream:
                for index in range(cursor.position, horizon):
                    if index % 32 == 0 and (
                        session.cancelled.is_set() or perf_counter() - started > SEEK_DEADLINE
                    ):
                        raise ServiceError("export_cancelled_or_expired")
                    frame = cursor.advance()
                    if frame is None:
                        break
                    item = frame.scored.observation
                    pending = cursor.alarm.pending
                    if not first_position:
                        if (
                            (item.clock, item.source_row) != (alarm.start, alarm.first_row)
                            or pending is None
                            or (pending.id, pending.segment) != (alarm.id, alarm.segment)
                        ):
                            continue
                        first_position = frame.index
                    rows += 1
                    if rows > MAX_ROWS:
                        raise ServiceError("export_row_limit_exceeded", 413)
                    payload = session.payload(frame)
                    payload.pop("sequence")
                    payload["generation"] = generation
                    encoded = (
                        json.dumps(payload, allow_nan=False, separators=(",", ":")) + "\n"
                    ).encode()
                    written += len(encoded)
                    if written > MAX_EXPORT_BYTES - 2 * METADATA_BYTES:
                        raise ServiceError("export_byte_limit_exceeded", 413)
                    stream.write(encoded)
                    if (item.clock, item.source_row) == (alarm.end, alarm.last_row):
                        if pending is None or (pending.id, pending.segment) != (
                            alarm.id,
                            alarm.segment,
                        ):
                            raise ServiceError("incident_boundary_changed")
                        last_position = frame.index
                        break
            if not last_position:
                raise ServiceError("incident_evidence_unavailable")
            data = ReplayMetadata(
                first_position=first_position,
                last_position=last_position,
                id=identity,
                session=session.id,
                generation=generation,
                incident=IncidentRecord.model_validate(asdict(alarm)),
                rows=rows,
                source_clock=source,
                provenance=Row.validate_python(provenance),
                model_hashes=loaded.artifacts,
                protocol_sha256=loaded.protocol_hash,
                configuration_sha256=hashlib.sha256(_configuration_bytes(settings)).hexdigest(),
                configuration=settings,
                annotation_assumption=loaded.annotation,
                environment={
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    **{
                        name: version(name)
                        for name in ("machinarch", "numpy", "scikit-learn", "torch", "safetensors")
                    },
                },
                model_commit=loaded.commit,
            )
            write_manifest(stage / "incident.json", data)
            (stage / "VERIFY.txt").write_text(
                "Run machinarch incident verify <bundle-directory>.\n"
                "SHA-256 verifies content relative to a trusted manifest.\n"
                "MetroPT-3 source telemetry is CC BY 4.0. Credit UCI and the dataset authors.\n"
                "Citation and source URL are in incident.json for MetroPT-3.\n"
                "License text: https://creativecommons.org/licenses/by/4.0/\n"
                "Telemetry has been normalized and selected for the incident.\n",
                encoding="utf-8",
            )
            files = {name: hash_file(stage / name, MAX_EXPORT_BYTES) for name in FILES}
            if sum(item.bytes for item in files.values()) > MAX_EXPORT_BYTES - METADATA_BYTES:
                raise ServiceError("export_byte_limit_exceeded", 413)
            write_manifest(stage / "manifest.json", Inventory(version=2, files=files))
            _verify(stage, identity)
    finally:
        cursor.close()
    return data
