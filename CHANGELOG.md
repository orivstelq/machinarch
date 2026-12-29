# Changelog

## 1.1.0rc1 (local)

- Use the same gap boundary for local import and causal scoring. Prevent reuse of an incompatible fit and check recorded numerical dependencies on equipment load.
- Return profile-local query bounds, including microseconds and explicit ambiguity handling.
- Limit finalization to the newly sealed time range. Add optional confirmation-centered history to the existing collector endpoint.
- Scope case links to the originating replay or collector. Restore the confirmation cursor with one action and show missing score reasons.
- Show event-level coverage and disabled calibration in Validation. Keep the frozen detector inventory and replay defaults.

## 1.0.0

- Provide Workstation, Cases, Validation and Registry in two local themes.
- Import profile-bound CSV/Parquet data and verify provenance; monitor eligible local collectors with the shared causal replay engine.
- Compare verified incidents at confirmation, retain structured reviews, and download printable HTML from version-1 or version-2 evidence.
- Show accepted and equipment benchmark results with explicit coverage and clock limitations. The dynamic equipment TCN remains experimental.

## 0.2.0 candidate

- Add authenticated, durable event-time intake with idempotent sample IDs, bounded reordering and UTC telemetry inspection.
- Retain verified incident review across sessions and strengthen exported replay evidence.
- Report recent quality and coverage separately from anomaly scores, and label stale drift inputs.


## 0.1.0

Experimental prerelease.

- Verify, normalize and inspect local MetroPT-3 telemetry with bounded queries, explicit quality reasons and deterministic synthetic fault fixtures.
- Run causal MAD, EWMA, PCA, Isolation Forest and temporal convolutional autoencoder detectors. Apply frozen validation thresholds and evaluate against chronological partitions.
- Replay authenticated local streams with bounded SSE history, deterministic seek, retained incidents, advisory drift diagnostics and local evidence export.
- Inspect five workstation views for operations, telemetry, incidents, evaluation and saved experiments.
- Install from a source distribution or a production wheel with bundled workstation assets and third-party notices.

MetroPT-3 event alignment remains unresolved. Real-data event results are conditional source-local comparisons. See the [known limitations](docs/limitations.md).
