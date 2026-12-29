# Local equipment and datasets

The local dataset format is separate from the frozen MetroPT-3 registry and synthetic benchmark. An equipment profile describes how to interpret observations; it does not train a model or establish industrial operating limits.

Profile schema 1 defines:

- An equipment ID and display name, source clock column and clock policy. Use `offset` for timestamps with explicit offsets, `civil` for unzoned ordering, or `zoned` for naive timestamps with an explicit IANA timezone and daylight-saving ambiguity policy. Normalization preserves microsecond precision and the source clock text (ISO representation for native Parquet timestamps).
- An expected cadence, a gap multiplier, and `flag` or `reject` policies for gaps and missing source measurements. Flagged gaps interrupt causal continuity. A configured physical range requires units and a rationale. Analog flatline suspicion leaves valid readings intact.
- Source column mappings, channel IDs, units, subsystem, and analog or binary digital type. Ordered model input IDs are explicit. A derived difference uses two source analog channels with identical units. Invalid inputs yield unavailable derived values.
- Optional named regimes defined by conjunctions of inclusive bounds on current valid measurements. With rules configured, no unique match yields `unknown`; otherwise the profile has a single `normal` regime. Regime logic has no external expressions, labels, or future inputs.

An import retains an unchanged copy of the source file and records user-supplied origin and attribution, file integrity, the full profile, and a logical digest of the ordered observations. Source ordinal breaks clock ties. Repeated clocks and conflicting measurements are flagged separately, and regressions in acquisition order remain visible. Only a complete verified dataset becomes visible in the local registry.

## Import and inspect an unfamiliar asset

Save a profile such as `pump.json`. This example expects `time`, `feed_bar`, `suction_bar`, and `running` source columns. The identifiers and units below describe the normalized output.

```json
{
  "schema_version": 1,
  "equipment_id": "bench.pump",
  "display_name": "Bench pump",
  "clock": {"column": "time", "basis": "offset"},
  "cadence_s": 1,
  "gap_factor": 1.5,
  "channels": [
    {"name": "feed", "column": "feed_bar", "unit": "bar", "subsystem": "hydraulic", "kind": "analog"},
    {"name": "suction", "column": "suction_bar", "unit": "bar", "subsystem": "hydraulic", "kind": "analog"},
    {"name": "running", "column": "running", "unit": "1", "subsystem": "drive", "kind": "digital"}
  ],
  "derived": [
    {"name": "head", "left": "feed", "right": "suction", "unit": "bar", "subsystem": "hydraulic"}
  ],
  "regimes": [
    {"name": "running", "bounds": [{"channel": "running", "minimum": 1}]},
    {"name": "stopped", "bounds": [{"channel": "running", "maximum": 0}]}
  ],
  "model_inputs": ["head", "running"]
}
```

```sh
machinarch dataset validate-profile pump.json
machinarch dataset import pump-test pump.csv --profile pump.json \
  --origin 'Local pump test stand, acquisition 01' --attribution 'Lab telemetry; private'
machinarch dataset inspect-local pump-test
machinarch dataset query-local pump-test --start 2026-01-01T00:00:00Z --end 2026-01-01T00:01:00Z
machinarch dataset verify-local pump-test
```

The same profile can import `pump.parquet` under a new dataset ID. CSV is UTF-8, comma-separated, with a header and one record per physical line. Parquet accepts flat tables with up to 256 fields, including native timestamps up to microsecond precision and scalar measurement columns. Unused columns remain in the retained original file. An offset-clock text field uses ISO timestamps with `T` and an explicit offset; for civil or zoned clocks it omits the offset. Query bounds use the same policy. The query emits numeric quality codes from [the specification](../SPEC.md#validity-and-rules), a flatline mask indexed by profile signal order, and nullable readings.

The import caps source bytes at 256 MiB and observations at two million. CSV lines and Parquet text fields are capped at 4 KiB. Each Parquet stage allows up to 2,048 parts, 64 MiB per part, and 512 MiB total. DuckDB memory, thread, and spill limits apply to sorting and reading; total process RSS is measured separately. A particularly small batch limit may exhaust part capacity. The import retains known source metadata and does not infer units or guess clock policy.

Use `machinarch dataset preset metropt3` or `machinarch dataset preset synthetic` to print a built-in definition. The Synthetic preset describes wide rows with canonical signal names and an offset timestamp; the benchmark generator uses its own frozen interface.

The frozen MetroPT-3 and Synthetic workflows continue to use their existing artifact contracts and partition rules. Separate profile IDs and local dataset identities never authorize reusing their trained models on an unfamiliar dataset.

## Fit and score a local model

Choose chronological boundaries before fitting. For a 1 Hz trace starting at midnight and lasting an hour, a starting split is:

```json
{
  "fit_start": "2026-01-01T00:00:00Z",
  "monitor_start": "2026-01-01T00:15:00Z",
  "validation_start": "2026-01-01T00:30:00Z",
  "test_start": "2026-01-01T00:45:00Z",
  "end": "2026-01-01T01:00:00Z"
}
```

Save this as `split.json`, then run:

```sh
machinarch equipment fit pump-test split.json runs/equipment/pump-01 --detector tcn-autoencoder
machinarch equipment score pump-test runs/equipment/pump-01/tcn-autoencoder \
  --start 2026-01-01T00:49:00Z --end 2026-01-01T01:00:00Z
```

Fit, internal monitor, validation and test are half-open ranges. The internal monitor, validation and test each have an embargo of at least 240 s and at least the maximum tolerated history span. The CLI example begins scoring after that embargo with fresh causal state. Fit uses the fit slice and may choose the neural epoch using the monitor slice; threshold calibration uses only validation. Each supported regime needs at least 128 eligible fit windows, and the TCN needs at least 128 monitor windows in that regime. The artifact pins the exact profile, including ordered inputs, units and rules, plus the fit and monitor identities and validation cutoff. A different dataset with the same profile can be scored. A changed profile needs its own model.

The score stream carries numeric quality codes, a score or an explicit unavailable reason, and alarm state. TCN provides signed residuals in the selected input units. CPU is the default; `--device mps` applies only to the TCN and may differ numerically. Other choices are `mad`, `ewma`, `pca`, `isolation-forest`, `constant`, and `seeded-random`. The equipment CLI is separate from the accepted replay and collector model registry. See [protocols and measured results](equipment-validation.md).

## Clock and model compatibility in 1.1.0rc1

Registry supplies exact microsecond query strings. Offset inputs use UTC. Civil clocks stay civil. Zoned query fields use the declared IANA zone, while their plot ticks use UTC. If the default exclusive end falls in a repeated hour that cannot round-trip under the declared ambiguity rule, enter a resolvable upper bound. Never infer a zone for MetroPT-3 annotations.

Import and scoring compare the integer microsecond delta against the same boundary, computed as the integer part of `cadence_s × 1,000,000 × gap_factor`. Equality stays continuous. Earlier scoring rounded cadence first. When the two integer boundaries differ, the scoring contract includes the corrected limit. A previous fit with the old limit will fail compatibility checks. Retain its original environment and evidence. Use a separate folder for any new fit. Existing normalized data and logical digests remain unchanged.

Every declared source column must be present. The profile orders model inputs independently of source column order. Units are declarations with no automatic conversion. Signals outside the input list can still affect eligibility through regime rules. Equipment artifacts now require the recorded numerical dependency versions as well as the matching profile, protocols, calibration and tensor inventory.
