"""Read-only adapters for accepted datasets, runs, and evaluation evidence."""

from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter

from machinarch.learning import runs as classical
from machinarch.learning.artifacts import Artifact, fingerprints, load
from machinarch.learning.detectors import CLASSICAL, DetectorId, Model
from machinarch.learning.pipeline import Data, ScoringRecord
from machinarch.learning.protocol import PROTOCOL_SHA256, AlarmPolicy, DatasetKind, frozen_protocol
from machinarch.neural import runs as neural
from machinarch.neural.artifacts import NeuralArtifact
from machinarch.neural.model import NeuralModel, select_device
from machinarch.neural.protocol import EXPERIMENT_SHA256, Device, experiment
from machinarch.telemetry.acquire import (
    MANIFEST_LIMIT,
    DatasetError,
    FileDigest,
    hash_file,
    read_manifest,
    registry,
)

DEFAULT_RUNS = {
    ("metropt3", DetectorId.TCN): "083df54953df49f89b7e2104d8f9bc95",
    ("synthetic", DetectorId.TCN): "acdb1f5fd36647598a5bd01c1608cc7c",
    ("metropt3", DetectorId.PCA): "7f5f5e2315aa4f46b1064a19f0adf346",
    ("synthetic", DetectorId.PCA): "471e52d9fcb44435a00a6982e70d69c6",
}
MAX_REGISTRY_ENTRIES = 256
SERVICE_DETECTORS = (*CLASSICAL, DetectorId.TCN)
PartitionName = Literal["train", "validation", "test"]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


@dataclass(frozen=True)
class Loaded:
    run: str
    folder: Path
    data: Data
    model: Model | NeuralModel
    threshold: float | None
    cadence: int
    policy: AlarmPolicy
    protocol_hash: str
    artifacts: dict[str, FileDigest]
    run_digest: FileDigest
    training_hash: str
    commit: str
    annotation: str | None
    load_seconds: float
    model_load_seconds: float = 0.0

    @property
    def gap_seconds(self) -> int:
        return int(self.cadence * self.data.protocol.gap_factor)


@dataclass(frozen=True)
class Registry:
    data_root: Path
    runs_root: Path
    work_root: Path

    def load(
        self, dataset: DatasetKind, run: str | None, detector: DetectorId | None, device: Device
    ) -> Loaded:
        started = perf_counter()
        protocol = frozen_protocol()
        if run is None:
            default_kind = detector or DetectorId.TCN
            run = DEFAULT_RUNS.get(
                (dataset, default_kind if default_kind is DetectorId.TCN else DetectorId.PCA)
            )
            assert run is not None
        if neural.is_neural(self.runs_root, run):
            if detector not in (None, DetectorId.TCN):
                raise DatasetError("requested detector does not match the saved neural run")
            folder, meta = neural.read_run(self.runs_root, run)
            if dataset != meta.dataset:
                raise DatasetError("run does not belong to the requested dataset")
            data = Data.open(dataset, protocol, meta.resources, self.data_root)
            if data.identity != meta.dataset_sha256:
                raise DatasetError("run and verified dataset identity differ")
            model_started = perf_counter()
            neural_model = neural.load_model(folder, meta, experiment(protocol))
            neural_model.device = select_device(device)
            neural_model.model.to(neural_model.device)
            model_elapsed = perf_counter() - model_started
            neural_artifact = NeuralArtifact.model_validate_json(
                read_manifest(folder / "model/artifact.json")
            )
            return Loaded(
                run,
                folder,
                data,
                neural_model,
                neural._calibration(folder).threshold,
                meta.cadence_seconds,
                protocol.alarm,
                EXPERIMENT_SHA256,
                {"metadata": meta.artifact, "weights": neural_artifact.weights},
                hash_file(folder / "neural.json", MANIFEST_LIMIT),
                meta.fit_data_sha256,
                meta.commit_sha,
                meta.annotation_assumption,
                perf_counter() - started,
                model_elapsed,
            )
        if device != "cpu":
            raise DatasetError("MPS requires a neural model")
        folder, record = classical.read_run(self.runs_root, run)
        kind = detector or (DetectorId.PCA if DetectorId.PCA in record.detectors else None)
        if kind is None:
            choices = [item for item in record.detectors if item in CLASSICAL]
            if len(choices) != 1:
                raise DatasetError("select an accepted detector for this run")
            kind = choices[0]
        if kind not in CLASSICAL or kind not in record.detectors or dataset != record.dataset:
            raise DatasetError("requested detector or dataset does not match the saved run")
        data = Data.open(dataset, protocol, record.resources, self.data_root)
        if data.identity != record.dataset_sha256:
            raise DatasetError("run and verified dataset identity differ")
        model_started = perf_counter()
        model = load(
            folder / kind.value,
            protocol,
            training_hash=record.train.logical_input_sha256,
            commit=record.commit_sha,
            detector=kind,
            expected_meta=record.model_meta[kind.value],
        )
        model_elapsed = perf_counter() - model_started
        artifact = Artifact.model_validate_json(read_manifest(folder / kind.value / "model.json"))
        return Loaded(
            run,
            folder,
            data,
            model,
            classical._controls(folder, record).thresholds[kind.value],
            record.cadence_seconds,
            record.alarm_policy,
            PROTOCOL_SHA256,
            dict(fingerprints(folder / kind.value, artifact)),
            hash_file(folder / "run.json", MANIFEST_LIMIT),
            record.train.logical_input_sha256,
            record.commit_sha,
            record.exploratory_annotation_assumption,
            perf_counter() - started,
            model_elapsed,
        )

    def run_ids(self) -> list[str]:
        root = registry(self.runs_root)
        if not root.exists():
            return []
        entries = list(islice(root.iterdir(), MAX_REGISTRY_ENTRIES + 1))
        if len(entries) > MAX_REGISTRY_ENTRIES:
            raise DatasetError("run registry exceeds local inventory capacity")
        return sorted(path.name for path in entries if classical.RUN_ID.fullmatch(path.name))

    def describe(self, run: str) -> dict[str, JsonValue]:
        if neural.is_neural(self.runs_root, run):
            _, meta = neural.read_run(self.runs_root, run)
            return {
                "id": run,
                "dataset": meta.dataset,
                "detectors": [DetectorId.TCN.value],
                "seed": meta.training_seed,
                "annotation_assumption": meta.annotation_assumption,
                "authoritative_event_metrics": meta.dataset == "synthetic",
            }
        _, record = classical.read_run(self.runs_root, run)
        return {
            "id": run,
            "dataset": record.dataset,
            "detectors": [x.value for x in record.detectors],
            "seed": None,
            "annotation_assumption": record.exploratory_annotation_assumption,
            "authoritative_event_metrics": record.dataset == "synthetic",
        }

    def metadata(self, run: str) -> dict[str, JsonValue]:
        """Project verified saved run information onto a path-free wire contract."""
        if neural.is_neural(self.runs_root, run):
            folder, meta = neural.read_run(self.runs_root, run)
            report = neural.inspect(self.runs_root, run)
            path = folder / "model" / "artifact.json"
            if hash_file(path, MANIFEST_LIMIT) != meta.artifact:
                raise DatasetError("neural model metadata integrity mismatch")
            artifact = NeuralArtifact.model_validate_json(read_manifest(path))
            if hash_file(folder / "model" / "weights.safetensors", 1024**2) != artifact.weights:
                raise DatasetError("neural model weights integrity mismatch")
            frozen = experiment(frozen_protocol())
            train_start, train_end = frozen_protocol().split(meta.dataset).bounds("train")
            model: dict[str, JsonValue] = {
                "architecture": artifact.architecture.model_dump(mode="json"),
                "artifact_sha256": meta.artifact.sha256,
                "bytes": meta.artifact_bytes,
                "threshold": neural._calibration(folder).threshold,
                "latency_ms": dict(meta.latency_ms),
                "calibration": neural._calibration(folder).detail,
            }
            identity: dict[str, JsonValue] = {
                "dataset": meta.dataset,
                "dataset_sha256": meta.dataset_sha256,
                "protocol_sha256": meta.experiment_sha256,
                "commit_sha": meta.commit_sha,
                "training_seed": meta.training_seed,
                "feature_names": list(frozen.input_order),
                "feature_schema_sha256": artifact.feature_schema_sha256,
                "models": {DetectorId.TCN.value: model},
                "training": {
                    "start_clock_s": train_start,
                    "end_clock_s": train_end,
                    "fit_last_clock_s": meta.fit_last_clock_s,
                    "monitor_first_clock_s": meta.monitor_first_clock_s,
                    **meta.trace.model_dump(mode="json"),
                },
                "environment": {
                    "hardware": meta.hardware,
                    "device": meta.device,
                    **artifact.dependencies,
                },
            }
        else:
            folder, record = classical.read_run(self.runs_root, run)
            report = classical.report_bundle(folder, record)
            controls = classical._controls(folder, record)
            classical_models: dict[str, JsonValue] = {}
            for kind in record.detectors:
                saved = record.model_meta[kind.value]
                if hash_file(folder / kind.value / "model.json", MANIFEST_LIMIT) != saved:
                    raise DatasetError("classical model metadata integrity mismatch")
                classical_models[kind.value] = {
                    "artifact_sha256": saved.sha256,
                    "bytes": record.model_bytes[kind.value],
                    "threshold": controls.thresholds[kind.value],
                    "fit_seconds": record.fit_seconds_by_detector.get(kind.value),
                    "calibration": controls.details.get(kind.value),
                }
            identity = {
                "dataset": record.dataset,
                "dataset_sha256": record.dataset_sha256,
                "protocol_sha256": record.protocol_sha256,
                "commit_sha": record.commit_sha,
                "training_seed": frozen_protocol().seed,
                "feature_names": list(record.feature_names),
                "feature_schema_sha256": record.feature_schema_sha256,
                "models": classical_models,
                "training": {
                    **record.train.model_dump(mode="json"),
                    "seconds": record.training_seconds,
                },
                "environment": dict(record.environment),
            }
        validation = ScoringRecord.model_validate_json(read_manifest(folder / "validation.json"))
        return {
            "id": run,
            **identity,
            "validation": {
                **validation.partition.model_dump(mode="json"),
                "rows_per_second": validation.rows_per_second,
            },
            "evidence": {
                "original": "evaluation" in report,
                "fresh": "evaluation-fresh" in report,
            },
        }

    def benchmark(self, run: str, *, fresh: bool = False) -> JsonValue:
        if neural.is_neural(self.runs_root, run):
            return neural.inspect(self.runs_root, run).get(
                "evaluation-fresh" if fresh else "evaluation"
            )
        if fresh:
            return None
        folder, meta = classical.read_run(self.runs_root, run)
        return classical.report_bundle(folder, meta).get("evaluation")

    def comparison_ids(self) -> list[str]:
        folder = registry(self.runs_root / ".comparisons")
        if not folder.exists():
            return []
        entries = list(islice(folder.iterdir(), MAX_REGISTRY_ENTRIES + 1))
        if len(entries) > MAX_REGISTRY_ENTRIES:
            raise DatasetError("comparison registry exceeds local inventory capacity")
        return sorted(path.name for path in entries if classical.RUN_ID.fullmatch(path.name))

    def comparison(self, identity: str) -> JsonValue:
        folder = classical.run_dir(self.runs_root / ".comparisons", identity)
        manifest = neural.ComparisonIntegrity.model_validate_json(
            read_manifest(folder / "integrity.json")
        )
        for name, expected in (
            ("comparison.json", manifest.comparison),
            ("fresh-classical.json", manifest.fresh_classical),
        ):
            if expected is not None and hash_file(folder / name, MANIFEST_LIMIT) != expected:
                raise DatasetError("benchmark comparison integrity mismatch")
        return TypeAdapter(JsonValue).validate_json(read_manifest(folder / "comparison.json"))


def offline(loaded: Loaded) -> tuple[Path, ScoringRecord, list[DetectorId]]:
    folder = loaded.folder
    if isinstance(loaded.model, NeuralModel):
        stage, scoring, _ = neural.read_scored(folder, False)
        return stage / "test", scoring, [DetectorId.TCN]
    stage = registry(folder / "scored")
    integrity = classical.TestIntegrity.model_validate_json(read_manifest(stage / "integrity.json"))
    if (
        loaded.run_digest != integrity.run
        or hash_file(stage / "score.json", MANIFEST_LIMIT) != integrity.score
    ):
        raise DatasetError("classical score manifest integrity mismatch")
    meta = classical.Run.model_validate_json(read_manifest(folder / "run.json"))
    record = ScoringRecord.model_validate_json(read_manifest(stage / "score.json"))
    if record.partition.phase != "test":
        raise DatasetError("parity requires a saved held-out score partition")
    return stage / "test", record, meta.detectors
