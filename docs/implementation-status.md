# Machinarch V1.0 implementation status

- Authority: `~/kinetic/machinarch`, local branch `release/machinarch-v1`, based on `7de0592cb832793b89fd310579bbbb1c027f8f86` (`upgrade/field-telemetry`). The annotated `v0.1.0` prerelease and the restoration checkout are preserved.
- Scope: approved V1.0 only. The allowance ends at the verified local Milestone 5 release candidate or $18 estimated cumulative API spend. The API hard limit is $20. No publication is authorized.
- Design references: [V1.0.0 design record](REDESIGN_SPEC.md) and the assets in `assets/brand-v2/`.

| Milestone | Status |
| --- | --- |
| Baseline and generic equipment | Verified on `release/machinarch-v1` at `cccf77e4b750c2c8c6ba78e4b0a06c8f470014d7`. |
| Shared scoring, live monitoring, and recovery | Verified on `release/machinarch-v1` at `34372fc7e0d2591f70509c48874e3f2fad350aad`. |
| Detectors and evaluation | Verified on `release/machinarch-v1` at `7a268bfbaeccafc82e68936a483d50dcaec31510`. |
| Workstation, Cases, Validation, and Registry | Accepted at `6d36b356b940a160b655b024be4a00b5f9bfd1cd`. |
| Reports and verified release candidate | See [V1.0.0 release verification](release-verification.md). |

## Baseline verification

The fresh baseline runs against the field-telemetry commit above using locked CPython 3.12.16 and an invocation-scoped Node 24.14.1/npm 11.11.0 toolchain. The tracked source is separate from the untracked design references and ignored local datasets, registries, and release artifacts.

- Ruff and strict Mypy passed; backend Pytest: 200 passed. The existing Starlette test-client deprecation warning remains. Source formatting passed; the untracked redesign reference has a formatting deviation in a Python example.
- Frontend typecheck and lint passed; Vitest: 9 passed. Production build passed with the existing ECharts chunk-size and React Router directive warnings.
- Locked Python and npm advisory checks reported no known vulnerabilities at baseline.
- Generated OpenAPI and TypeScript bindings matched. The source archive and production wheel built; an isolated wheel install passed CLI, configuration and asset smoke checks and all six Playwright tests.
- MetroPT-3 `dataset verify` reproduced all 1,516,948 rows and the original logical digest. All five CPU detectors matched the saved offline scores exactly over 660,116 test observations, with the same coverage, threshold crossings, and finalized incidents.

Phase 0 verified the raw MetroPT-3 provenance and all 371 normalized part hashes, release archive checksums, and a historical evidence bundle. Saved parity and performance evidence is in [the evaluation protocol](evaluation.md) and [release verification](release-verification.md); those measurements predate the V1 changes.

## Milestone 1: equipment and local ingestion

The [equipment workflow](equipment.md) now validates profile JSON, prints the MetroPT-3 and Synthetic presets, and imports, inspects, queries, and verifies versioned local datasets via the CLI. The existing MetroPT-3 acquisition and normalized artifact contracts and the frozen synthetic generator remain available. Generic scoring, secondary benchmark adapters, and the Registry UI are outside this milestone.

On the Apple Silicon development machine, 100,000 generated pump observations imported in 2.04 s from CSV at 214.8 MiB peak process RSS and 2.63 s from Parquet at 194.0 MiB. Both produced 25 parts and verified the same ordered logical digest. The measurement includes source retention, normalization and the prepublication verification pass. These are single runs of a synthetic fixture, not general throughput targets.

The built-in profile imported and verified the full MetroPT-3 CSV separately: 1,516,948 rows, 371 parts, 363 observed gap boundaries, 54.91 s import time, and 469.9 MiB peak process RSS. The schema-specific local dataset digest is distinct from the accepted legacy registry digest.

Milestone checks: 205 Pytest, 9 Vitest and 6 installed-wheel Playwright tests passed. Ruff, strict Mypy, frontend type checking and lint, generated contracts, production build, and source and wheel inventory checks passed. The installed wheel independently imported, queried and verified a pump fixture. Legacy MetroPT-3 verification reproduced its original logical digest, and synthetic TCN replay matched the stored offline result, including both incidents. Dependency locks were unchanged. The baseline warning notes still apply.

## Milestone 2: shared scoring, monitoring and recovery

The [collector monitor](intake.md#score-a-live-collector) uses the same causal features, detector inference and incident policy as accepted historical replay. A compatible compressor collector can attach a verified model and validation threshold. Incoming Telemetry displays finalized scores, availability and incidents. The attachment is durable; restart rebuilds score and alarm state in ordered, bounded pages from the committed intake log. Custom equipment remains importable and queryable; the current saved models require their existing compressor inputs and cadence.

[Replay checkpoints](streaming.md#seek-checkpoints) restore the feature engine, pending scored rows, incident state, rolling quality, and drift freshness. Clock and position seek tests compare both sides of restoration against sequential scoring. Failed and cancelled seeks preserve the previous position. Evidence reconstruction uses the nearest compatible prior checkpoint and the existing bundle verifier. Replay checkpoints are in-memory; a new session reconstructs a cold prefix.

On the Apple Silicon development machine, CPU TCN seek to MetroPT-3 test row 630,000 took **31.34 s** cold, or **30.94 s** in a new session. Twelve warm seeks alternating between rows 630,000 and 630,017 took **0.35 ms median / 24.54 ms maximum** including the next step. The first nearby seek took 24.54 ms; subsequent seeks reused retained destinations. Restart to row zero and its first step took **206.8 ms**. Process high-water RSS was **397.9 MiB** in this run. At row 630,001, the delivered frame, quality, drift and alarm state matched across the cold, warm and reopened paths. These are local measurements; the 250 ms target does not describe cold seeks.

The real loopback demo finalized 136 observations, scored 123, and produced one finalized incident. Restart restored the identical monitor response in 2.44 s from process launch. A separate forced process termination left a hot SQLite journal; reopening recovered the committed attachment without a new collector write. Synthetic and MetroPT-3 CPU TCN replay matched stored offline scoring and incidents over 4,800 and 660,116 observations, respectively. Both cold and checkpointed synthetic evidence bundles verified and contained identical telemetry bytes across 59 incident observations.

Milestone checks passed: 216 Pytest tests (including Milestone 1 ingestion), 9 Vitest tests, and 7 installed-wheel Playwright tests. Ruff, strict Mypy, frontend type checking and lint, generated contracts, the production build, package inventories, and the installed-wheel profile CLI passed. Dependency locks are unchanged; the existing deprecation and frontend build warnings remain.

## Milestone 3: equipment detectors and validation

The [equipment fit and score CLI](equipment.md#fit-and-score-a-local-model) supports profile-bound classical detectors and a dynamic-channel causal TCN with signed residuals and a training-only regime OOD gate. Chronological windowing, independent internal monitoring, validation-only thresholds and bounded numeric artifacts keep future observations out of fit. The accepted model registry, partitions, calibrations and evidence path remain compatible.

[Recorded comparisons](equipment-validation.md#recorded-results) include both frozen Synthetic tests, MetroPT-3's conditional source-clock experiment, publisher Kaggle SKAB v1 (AGPL-3.0), and separate official NASA C-MAPSS FD002/FD004 engine-cycle experiments. The NASA edition's license is unspecified; CC0 and redistribution rights remain unverified. Irregular SKAB clocks and incomplete MetroPT-3 truth limit the metrics that can be reported. Raw datasets and trained weights are excluded from source and packages.

The dynamic TCN did not improve operational detections: zero confirmations on either Synthetic test and zero of two conditional MetroPT-3 events. SKAB validation disabled its TCN alarm, and the test scored only 13.1% of observations. The candidate was not promoted. C-MAPSS results show later-cycle score shifts, not event detection or remaining life. The accepted CPU model remains the default.

Detailed reports and verified numeric model bundles were retained locally under `artifacts/equipment-validation-v1/`. Synthetic CPU/MPS comparison found identical score availability, threshold decisions and incident records, with a maximum absolute score difference of `1.67×10⁻⁵`. The accepted Synthetic PCA and Synthetic/MetroPT-3 TCN replay checks still matched their stored offline results.

Milestone checks passed: 219 Pytest, 9 Vitest and 7 installed-wheel Playwright tests; Ruff, strict Mypy, frontend lint and type checks, production build, package inventory and unchanged OpenAPI. The new isolated wheel imported and verified a 3,600-row pump CSV, trained a two-input TCN, and emitted 624 finite scores with signed residuals over 660 test-range observations. Dependency locks and both frozen protocol files are unchanged.

## Milestone 4: industrial workstation

- **Workstation:** elapsed-time plots use the same clock for sensor lanes, score, alarms, and quality/regime ribbons. The cursor inspects actual observations and respects gaps and invalid values. Replay, historical ranges, and finalized collector samples use the existing local data paths.
- **Cases:** the queue links retained replay, collector and verified saved cases. Replay context is reconstructed within a bounded window; verified evidence supplies recorded rows when the source or model is unavailable. Up to four same-dataset bundles can overlay at confirmation. Different model runs can overlay their physical signals, but incompatible scores do not share an axis. Triage is persisted per bundle with optimistic concurrency and bounded revision history.
- **Validation:** the equipment view projects local benchmark artifacts for Synthetic, MetroPT-3, SKAB and C-MAPSS FD002/FD004. Accepted frozen comparisons remain available. Replay defaults compare the accepted reference models' observed validation alarm rates under the frozen budget. The dynamic equipment TCN remains experimental.
- **Registry:** the browser imports and verifies bounded CSV/Parquet sources using immutable equipment profiles. It can inspect provenance and schema, attach a compatible saved detector to a local HTTP collector, and compare up to two saved runs.

### Verification

Ruff lint and formatting, strict Mypy, 220 Pytest tests, frontend type checking and lint, and 9 Vitest tests passed. Generated OpenAPI and TypeScript matched. The production build, source distribution, and isolated wheel checks passed. Eight installed-wheel Playwright tests passed, including real CSV import, collector attachment, concurrent review protection across restart, and replay recovery. The binary Parquet upload also passed digest verification and returned explicit validity on a local range query. Two browser-exported case bundles independently passed the installed CLI verifier and returned the exact confirmation row via the saved-context endpoint without the originating run or dataset installed. The dependency locks and both frozen protocols are unchanged; the locked Python and npm audits reported no known vulnerabilities. Existing Starlette test-client and React Router bundling warnings remain.

Google Chrome captures from the installed wheel are kept locally under `artifacts/workstation-v1/`: `workstation-{alabaster,control-room}.png`, `cases-{alabaster,control-room}.png`, `validation-{alabaster,control-room}.png`, and `registry-{alabaster,control-room}.png`. The browser checks at 100% zoom cover 1280×800 and 1440×900 viewports in both themes; the Registry was also checked at 110%. Screenshots show saved Synthetic replay, aligned verified incidents, an actual equipment report, and a registered pump fixture. `verification.json` records the browser results; the data and images are kept out of source control.

The headed Chrome replay check completed all 660,116 frozen MetroPT-3 test observations on CPU in 72.46 s from Start to observed completion. The browser retained 2,048 rows. This is one local unpaced run; details are in `artifacts/workstation-v1/performance.json`.

### Known limits

The existing replay and collector detectors still require their supported compressor contract. Generic equipment can be imported and queried in the browser; profile-bound experimental fitting and scoring remain CLI workflows. Case triage and bundle export apply to saved replay evidence; collector cases show finalized history and the scores still retained by the live monitor. A saved bundle can contain no pre-event rows when reconstructing artifacts are unavailable. Case deviations use the observed pre-event median; accepted playback attribution remains unsigned. The engine does not assign ISA priorities or infer physical root cause.

MetroPT-3 event links and labels use the conditional source clock, and unmatched alarms have unknown truth. SKAB irregular traces and C-MAPSS cycle experiments do not support the same event metrics. Source replay links apply to the original Synthetic and MetroPT-3 partitions; links are absent for SKAB, C-MAPSS, and the independently seeded Synthetic holdout. Equipment reports are checked against verified model inventories; displaying a saved report does not independently rerun its held-out scoring.

## Milestone 5: printable reports and release candidate

Cases can download a self-contained printable HTML report from a verified version-1 or version-2 bundle. The report identifies the manifest digest and saved review revision, shows confirmation measurements, validity and the recorded score trace, and leaves annotated onset unestablished. The original bundle remains the input to `machinarch incident verify`. The release keeps the accepted four-mode design, refines chart and transport labels, and separates confirmation-relative investigations from annotation-relative validation.

See the [release checks and measurements](release-verification.md), [wheel and source installation](install.md), and [screenshots in both themes](screenshots.md). No real industrial deployment has validated the application. Publication requires separate approval.
