# Collect and inspect local telemetry

Use the loopback service to accept observations from a local collector. Each registered device has a fixed channel and unit contract, an expected cadence, an allowed lateness window and optional analog limits. A sample carries an event ID and UTC epoch milliseconds. Attach dashboard access and any machine network to separate systems. This API accepts signed-in local collectors through the same bearer boundary as replay.

Start with new, private data, model and work directories. The sample sends only synthetic readings and does not need a model.

```sh
work=$(mktemp -d)
machinarch serve --port 18765 --data-dir "$work/data" --runs-dir "$work/runs" --work-dir "$work/streaming"
```

From a second terminal, provide the credential file path printed by the first command.

```sh
python examples/intake_collector.py --api http://127.0.0.1:18765 \
  --credential-file /absolute/path/to/credential
```

Open the Telemetry view in the authenticated workstation. Choose the synthetic device, inspect a signal and use **Follow samples** for a two-second refresh. The fixture includes reordered batches, missing current, an operator-configured pressure range, a cadence gap and suspected pressure flatlines. Live intake shows reported and invalid readings only after their event time is finalized. Historical queries and scoring replay remain available in their existing views.

## Score a live collector

For the scored example, start the service with the accepted Synthetic PCA run available in `--runs-dir`. Send the separate pressure-inconsistency demonstration:

```sh
uv run --locked python examples/intake_collector.py --api http://127.0.0.1:18765 \
  --credential-file /absolute/path/to/credential --scored
```

Choose `scored-compressor` in Incoming telemetry. With **Follow samples** enabled, the view shows its anomaly score, validation threshold, score availability, and retained incidents. The deliberately abnormal trace illustrates the workflow; it is not evaluation data.

Attach a device to a compatible saved compressor detector with `POST /api/v1/intake/monitor`. For example: `{"device":"scored-compressor","dataset":"synthetic","detector":"pca"}`. An explicit saved `run` may also be supplied. One attachment is active per workspace. A successful new attachment replaces the previous one; `DELETE /api/v1/intake/monitor` clears it. Neither changes raw samples. The operator selects the model's training domain. The device must supply the seven analog compressor channels and the `comp` and `dv_electric` bits with their registered units, and must declare the exact training cadence. Current saved detectors use whole seconds. Intake still retains millisecond timestamps; a subsecond row cannot enter the model's causal history and receives an unavailable score. Missing or invalid required readings also produce an unavailable score.

`GET /api/v1/intake/monitor` returns the active binding, processing position, available and unavailable counts, the most recent 128 score projections (join by `event_ms`) and up to 128 incidents. It returns `null` without an attachment. Catch-up uses bounded pages from the beginning of the finalized log. Benchmark date cutoffs and embargo do not apply to collector time. Pending intake rows remain outside scoring. Idle time does not create observations or finalize an incident; flushing only makes actual buffered observations eligible for scoring. Raw historical paging remains available at `/samples`.

The attachment and its verified model identity persist in the same local database. After a service restart, the monitor reloads that identity and rebuilds its features, alarm state and bounded history from the committed finalized rows. It reports `catching_up` until it reaches the observed finalized count. A missing or changed run degrades the monitor instead of substituting another model. The live monitor shares the processing worker with replay; an expensive replay operation can delay updates.

## Collector integration

Send `Content-Type: application/json`, the current local bearer credential and `X-Machinarch-Intent: control` for writes. The [OpenAPI contract](openapi.json) and [synthetic collector](../examples/intake_collector.py) include the payload shapes.

| Method and endpoint | Behavior |
| --- | --- |
| POST /api/v1/intake/devices | Register a fixed device profile. An identical re-registration is safe. Changing units or interpretation requires a new device ID. |
| GET /api/v1/intake/devices | Inspect registered source labels, revision, high-water time, finalized and pending row counts. An empty registry does not create files. |
| POST /api/v1/intake/devices/{id}/samples | Commit an atomic batch of up to 16 observations. Each accepted event ID can be retried with the same timestamp and values. |
| GET /api/v1/intake/devices/{id}/samples | Read up to 128 finalized observations. Without a cursor returns the latest page. With an exclusive `after_ms` cursor returns ascending event time. |
| POST /api/v1/intake/devices/{id}/flush | Seal the final buffered tail through the highest observed event time, using the current `expected_revision`. |
| GET /api/v1/intake/monitor | Read the current scoring progress, score projections, and retained incidents. |
| POST /api/v1/intake/monitor | Attach one device to a compatible verified run and threshold. |
| DELETE /api/v1/intake/monitor | Clear the persistent scoring attachment. |

At each accepted batch the service advances the watermark to highest observed event time minus allowed lateness, bounded by the previous sealed time. Timestamps at or below that watermark are final. A new late observation, conflicting event ID, different event ID for the same device clock or unknown channel rejects the whole batch. The device watermark does not advance on rejection. Exact retries remain recognized across restarts even when their events have already finalized. A conflict or stale flush returns 409, invalid schema or an event more than five minutes ahead of the server returns 422, a temporarily busy database returns 503 and capacity returns 507. Store event IDs and payloads in the collector until receipt confirms delivery. Preserve each rejected sample for operator investigation in the collector's own storage.

The SQLite rollback-journal transaction records acceptance and finalization together with the next quality state. The work directory is private and the database lives below `intake/`. Keep it on a trusted, local filesystem. To transfer or back up it, stop the service first and retain the complete directory. Process termination tests exercise an interrupted transaction and retry. Machine power-loss behavior depends on the host and storage. The application does not automatically delete or evict samples. Limits are 32 devices, 100,000 retained samples total, 512 pending observations per device and the existing 8 KiB body limit. When a capacity fails, use a new explicitly selected workspace after preserving the old one.

Missing values become null, and an actual zero remains valid. Digital observations outside 0 and 1 and analog values outside a registered range have a null quality projection. A gap is an observed interval longer than 1.5 times the declared cadence. This duration cannot establish exactly how many samples were lost. A flatline retains its numeric reading, resets at a gap or invalid observation, and suggests inspection. A declared limit is an operator's rule, not a vendor's safety threshold. Model scores are separate from sensor quality. Monitoring causes no automatic equipment action.

The revision and clock record observed ordering. They establish no authenticity beyond the trusted local collector credential. Keep raw sample databases and exported evidence out of source control.

## Inspect a confirmation

Use `GET /api/v1/intake/devices/{identity}/samples` with an optional `around_ms` UTC epoch millisecond anchor. A single read transaction selects at most half the requested limit immediately before the anchor, then uses the remaining slots for finalized readings at or after it. The default limit is 48 and the maximum is 128. An optional exclusive `after_ms` floor must precede the anchor. No interpolation fills a missing anchor. Omit the anchor for the existing latest-page or forward-cursor behavior.

Cases asks for up to 64 prior readings within the selected interval. The chart separates a missing score projection from a detector rejection. A fresh monitor and the samples page can reflect different committed positions. Incoming telemetry displays a current score only for the same event time as the latest finalized sample. A failed refresh leaves a warning beside the last successful data.

Finalization scans only times strictly above the previous committed watermark and at or below the new one. The existing device/time index and transaction suffice. The old watermark can advance without a sample at that exact instant. On restart the same boundary applies. The database format and rollback procedure are unchanged. Keep the complete stopped workspace and verify the original model manifests before reconnecting.

A collector case remains a bounded view. The retained score tail can expire while finalized readings still exist. Persistent replay reports require a verified replay bundle with matching provenance. No collector history is silently copied into the evidence store.

The [1.1.0 qualification notes](candidate.md#evidence-behind-the-release) describe the reversed-batch measurement, commit distribution and limitations. No change to the SQLite format is needed.
