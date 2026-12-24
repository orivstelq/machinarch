"""Wire schemas for replay sessions, incidents and asynchronous stream events."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue

from machinarch.learning.protocol import DatasetKind
from machinarch.neural.protocol import Device
from machinarch.streaming.alarms import AlarmState, IncidentPhase
from machinarch.streaming.controller import Status
from machinarch.streaming.engine import GapPolicy, PlaybackSpeed
from machinarch.streaming.registry import PartitionName
from machinarch.telemetry.acquire import Manifest
from machinarch.telemetry.metropt import Regime

Identity = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Finite = Annotated[float, Field(allow_inf_nan=False)]


class TelemetryFrame(Manifest):
    session_id: Identity
    sequence: int
    position: int
    generation: int
    source_row: int
    source_timestamp: str
    clock_s: int
    clock_basis: Literal["source_local", "synthetic_utc"]
    acquisition_clock_regression: bool
    measurements: dict[str, Finite | None]
    quality_codes: dict[str, int]
    measurement_reason: str | None
    feature_reason: str | None
    regime: Regime
    delta_seconds: int | None
    gap: bool
    flatline_mask: int
    detector: str
    model_run: Identity
    model_artifact_sha256: str
    score: Finite | None
    score_unavailable_reason: str | None
    threshold: Finite | None
    attribution: dict[str, Finite] | None
    incident_state: AlarmState


class IncidentRecord(Manifest):
    id: int
    state: IncidentPhase
    start: int
    end: int
    segment: int
    first_row: int
    last_row: int


class IncidentUpdate(IncidentRecord):
    generation: int


class ChannelCoverage(Manifest):
    reported_rows: int
    unreported_rows: int
    valid_rows: int
    missing_rows: int
    invalid_rows: int
    invalid_by_reason: dict[str, int]


class QualityWindowReport(Manifest):
    capacity_rows: int
    observed_rows: int
    first_position: int | None
    last_position: int | None
    first_source_row: int | None
    last_source_row: int | None
    first_clock_s: int | None
    last_clock_s: int | None
    scored_rows: int
    unscored_rows: int
    score_unavailable_reasons: dict[str, int]
    regime_rows: dict[str, int]
    gap_boundaries: int
    channels: dict[str, ChannelCoverage]


class SessionState(Manifest):
    quality_window: QualityWindowReport | None = None
    id: Identity
    dataset: DatasetKind
    run: Identity
    detector: str
    partition: PartitionName
    device: Device
    speed: PlaybackSpeed
    gap_policy: GapPolicy
    status: Status
    position: int
    generation: int
    sequence: int
    clock_s: int | None
    error: str | None
    frame: TelemetryFrame | None
    event_cursor: int
    earliest_event_cursor: int
    scenario: dict[str, JsonValue] | None
    diagnostics: dict[str, JsonValue]


class IncidentPage(Manifest):
    generation: int
    total_retained: int
    items: list[IncidentRecord]


class ExportReceipt(Manifest):
    bundle: Identity
    rows: int
    version: Literal[2]


class EventEnvelope(Manifest):
    version: Literal[1]
    session_id: Identity
    type: Literal[
        "session_status",
        "telemetry",
        "anomaly_score",
        "incident",
        "incident_finalized",
        "data_quality",
        "drift",
        "replay_completion",
        "error",
        "heartbeat",
    ]
    data: dict[str, JsonValue]


class ChannelInfo(Manifest):
    name: str
    source: str
    unit: str
    kind: Literal["analog", "digital"]


class EngineInfo(Manifest):
    api_version: Literal["1.0"]
    version: str
    devices: list[Device]
    channels: list[ChannelInfo]


class DatasetInfo(Manifest):
    id: DatasetKind
    available: bool
    clock_basis: str | None = None
    classification: str | None = None
    sha256: str | None = None
    raw_sha256: str | None = None
    license: str | None = None
    first_clock_s: int | None = None
    last_clock_s: int | None = None
    rows: int | None = None


class DatasetPage(Manifest):
    items: list[DatasetInfo]


class RunSummary(Manifest):
    id: Identity
    dataset: DatasetKind
    detectors: list[str]
    seed: int | None
    annotation_assumption: str | None
    authoritative_event_metrics: bool


class ModelSummary(RunSummary):
    detector: str


class RunPage(Manifest):
    items: list[RunSummary]
    total: int
    offset: int


class ModelPage(Manifest):
    items: list[ModelSummary]
    total: int
    offset: int


class RunMetadata(Manifest):
    id: Identity
    dataset: DatasetKind
    dataset_sha256: str
    protocol_sha256: str
    commit_sha: str
    training_seed: int | None
    feature_names: list[str]
    feature_schema_sha256: str
    models: dict[str, JsonValue]
    training: dict[str, JsonValue]
    validation: dict[str, JsonValue]
    environment: dict[str, JsonValue]
    evidence: dict[str, bool]


class BenchmarkReport(Manifest):
    available: bool
    report: JsonValue


class BenchmarkPage(Manifest):
    run_ids: list[Identity]
    comparison_ids: list[Identity]


class TelemetryPage(Manifest):
    dataset: Literal["metropt3"]
    items: list[dict[str, JsonValue]]


class SessionIndex(Manifest):
    session: SessionState | None
