# Architecture

## Telemetry and storage

Typer supplies the CLI. Pydantic validates configuration, typed samples, and manifests. The UCI acquisition path is explicit and bounded. Ingest and queries work from local files.

Ingest verifies raw provenance, frames bounded CSV records and processes them into typed Polars batches. NumPy computes differences across successive source clock values. DuckDB sorts by interpreted clock and source ordinal within its memory and spill settings. The quality engine keeps state across batches for duplicate groups, gap boundaries, analog flatlines, and valve regimes. It writes compressed wide Parquet parts and verifies their schema, row count and canonical logical digest before atomic publication.

The raw acquisition preserves source order. Offline replay yields chronological batches with source ordinal tie-breaking. The same normalized artifacts support parameterized DuckDB queries with fixed expressions, an allowlist of local Parquet files, and bounded output. Runtime memory consists of the engine buffers, native libraries, Python records, and other allocations. Measure total RSS independently of the DuckDB memory setting.

## M2 learning

The model input adapter uses verified observations and per-reading validity from M1. It leaves out M1's descriptive whole-file cadence and derived flags. The frozen protocol partitions the input. A bounded feature engine and a sampled training reservoir feed regime-specific NumPy and scikit-learn fits. All scoring uses the same feature engine and numeric model inference code.

Training publishes a calibrated run along with validation scores. Test scoring verifies this frozen run and publishes independent Parquet parts. Evaluation reads those scores to publish alarms, coverage and label-appropriate metrics. Internal registries use immutable stage directories and content digests. Neither labels nor unverified annotation assumptions enter the feature or fit interfaces.

## M3 temporal model

The shared causal feature state can emit synchronized analog and valve windows along the same replay path used for M2. Training samples bounded regime reservoirs and separates fit and monitor observations chronologically inside training. PyTorch fits a single causal encoder and decoder on CPU by default. Inference runs in evaluation and inference mode and emits one endpoint reconstruction score.

M3 calibrates with the accepted M2 alarm policy. A comparison reads verified original M2 scores and performs an independent fresh synthetic scoring pass with the saved numeric models and thresholds. Safetensors only supplies weights to a fixed local architecture. The experiment registry keeps neural evidence and new holdout identities alongside earlier runs.

## M4 replay service

The replay registry loads verified dataset and run inputs. A framework-independent cursor drives the existing partition stream and batch scorers, then advances the incremental incident machine per observation. The controller coordinates delivery, reconstructs seek prefixes and assigns replay generations. Advisory drift and incident export consume the same row information. The FastAPI transport validates local requests and exposes an SSE journal shared by all clients. [Streaming contract](streaming.md)

## M5 workstation

React routes share an in-memory session store and a single authenticated fetch-based SSE connection. Vite builds the app into optional Python package assets. The existing loopback request guard authorizes exact public shell and asset paths, and retains API authentication. The chart system uses one Canvas renderer with synchronized panes and bounded source observations. Experiments and evaluation project verified saved artifacts without fitting or recalibrating models. [Workstation architecture and commands](workstation.md)

The source distribution includes build prerequisites and the production wheel packages the workstation. The same FastAPI process serves static assets and authenticated API traffic. [Installation](install.md)

Keep sensor faults and missingness separate from machine anomaly scores. Missing and invalid scores carry a reason and an absent value.


## Collector intake and incident review

```mermaid
flowchart LR
    Client[Authenticated local collector] --> Intake[Event-time transaction]
    Intake --> SQLite[Samples, watermark and quality state]
    SQLite --> Telemetry[Incoming telemetry]
    Dataset[Verified offline dataset] --> Replay[Replay and causal inference]
    Replay --> Evidence[Verified incident bundle]
    Evidence --> Review[Persistent local incident review]
```

The intake database keeps immutable device profiles, event IDs, bounded reorder state and finalized quality. Its UTC timestamps are independent of MetroPT-3 source-local interpretation. Replay continues to use frozen model inputs. Review revisions bind to the verified incident bundle, so a later replay generation does not overwrite the earlier assessment.

## 1.1.0 compatibility

The collector seals only the newly committed event-time range using the existing device/time index. Confirmation-centered history uses a single read transaction. See [collector recovery and query semantics](intake.md#inspect-a-confirmation). Profile-local clock strings preserve microseconds and round-trip through the declared ambiguity policy. [The upgrade guide](candidate.md) explains how corrected gap limits affect older fits. Replay checkpoints, frozen scoring, evidence schemas and the local service boundary are unchanged.
