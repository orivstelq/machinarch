# Workstation

## Build and open

Use Node.js 24.14.1, npm 11.11 and the existing Python 3.12.16 environment.

```sh
uv sync --locked
npm --prefix workstation ci
npm --prefix workstation run build
uv run --no-sync machinarch serve --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/workstation`. Paste the bearer credential from the private file named by the CLI. The credential stays in tab memory; lock or refresh clears it. The only persistent browser preference is the selected theme. Reconnecting attaches to the current replay and marks unrecoverable history. A server restart creates a fresh credential and an empty replay registry; a configured collector monitor recovers from committed intake.

With assets available, `machinarch serve` serves both the static workstation and the protected API. The service stays API-only when no workstation build is present or when you pass `--api-only`. Vite is a build tool in this workflow. There is no production Node listener or dev proxy.

| Route | Work |
| --- | --- |
| `/workstation` | Switch among replay, live collector and historical range. Inspect synchronized elapsed-time plots, quality and regime ribbons, the direct cursor, XY pairs, attribution and advisory drift. |
| `/cases` | Investigate replay, collector and saved incidents; compare verified same-dataset cases at confirmation time, export replay evidence and record structured reviews. |
| `/validation` | Inspect immutable equipment experiment bundles and accepted comparisons, including validation cutoffs, coverage, alarm rates and supported event metrics. |
| `/registry` | Import CSV/Parquet with an explicit equipment profile, verify artifacts, attach a compatible collector detector, and compare two saved model runs. |

A model, dataset, partition, device or gap-policy change takes effect when you switch replay. Switching closes the single active backend session first. Start and resume use the configured delivery speed. Seek reconstructs the prefix and updates the generation only after the engine commits it. A long seek can take more than 15 seconds. Keep the page open until confirmation. The backend rate-limits seek and restart attempts. A failed reconstruction leaves the previous position available.

## Data and demonstration

The Workstation can open verified MetroPT-3 or Synthetic replay. Its default compares the saved validation calibrations of the accepted seed-1749 TCN and PCA: among enabled cutoffs with observed exposure within the frozen alarm budget, it chooses the lower observed validation incident rate. On the accepted registry this chooses the TCN for MetroPT-3 (2.200 vs. 5.634 incidents/day) and PCA for Synthetic (1.821 vs. 3.642). This is an alarm-burden choice, independent of test scores and event matches. If neither accepted reference is available, explicitly select a compatible saved run. Dynamic equipment TCN results are experimental and are not replay defaults.

To prepare a clean checkout for Synthetic replay, train a local run (this needs no industrial dataset):

```sh
uv run machinarch train synthetic --detector pca
uv run machinarch runs list
```

The original and fresh comparisons use completed records under the configured run registry. Equipment benchmark reports and verified model inventories live in `equipment-validation-v1/` alongside the configured service work directory. The default is `artifacts/equipment-validation-v1/`. See the [equipment evaluation commands](equipment-validation.md#reproduce-locally). Opening a report does not train a model or rerun evaluation. Historical range can read verified MetroPT-3 or immutable local CSV/Parquet registrations. For a browser import, select a file and supply a JSON profile, origin, and optional attribution. The API streams only that selected file and publishes through the existing verifier; it accepts no server filenames from the browser.

## Comparison and incident interpretation

MetroPT-3 timestamps remain in the dataset's civil clock coordinates. MetroPT-3 authoritative event accuracy is unavailable. Exploratory event results identify the frozen source-local matching assumption. Synthetic comparisons use their saved generator labels. The table preserves unavailable average precision, PR-AUC and frozen-slice VUS-PR values. Observed incident counts and ranking scores answer different questions. [Evaluation protocol](evaluation.md)

The browser retains up to 2,048 replay observations and the engine's retained incident page. Canvas lanes share an elapsed-time axis and direct crosshair. Hover inspects; click locks, horizontal drag zooms, Alt+wheel changes the time range, and Shift+wheel changes the vertical scale. `R` resets scale, `X` opens XY correlation, `B`/`I` toggle the signal rail and inspector, `Space` plays or pauses, arrows step through observations, Shift+arrows jump ten, and brackets jump to retained incidents. `E` opens the current case, and Cmd/Ctrl+K opens the command palette. Panel dividers resize by drag or arrow keys. MetroPT-3 historical queries retain bounded keyset pagination, while local profile queries display at most 512 observations per interval.

Cases reconstruct bounded pre/post-confirmation observations from the source and verified model, independently of browser retention. Saved evidence remains inspectable if reconstructing artifacts are unavailable; the view then displays only the verified bundle interval. Up to four saved cases from the same dataset can be aligned relative to each confirmation. The deviation matrix uses an observed pre-event median and reports unavailable baselines. The collector case view reads finalized intake history and reports where score projections have aged out. Existing replay evidence limits and bundle verification remain in force.

### Reading the current evidence

The Workstation cursor identifies the inspected row independently of the replay head. In Cases, use **t = 0** to lock the cursor at detector confirmation and bring it back into view. The dashed vertical line marks that instant. The preceding median can include abnormal readings. Neither that median nor a contribution rank establishes fault onset or cause.

Replay links carry the session and generation. Collector links carry the device, run manifest, detector digest and confirmation time. A stale or old number-only link requires a new queue selection. A saved bundle remains independently addressable by its ID. Live links are local navigation references and can appear in local browser history. Treat them as private.

In Validation, compare the scored and observed counts for the event itself. A disabled operating point cannot issue a confirmation. The common-coverage switch restricts the comparison matrix to the intersection of scored rows. The event and regime panels still describe each detector’s complete trace.

## Review a saved incident

On Cases, select a retained replay incident and choose **Export evidence**. The exact exported bundle opens in the review dock. Verify it with `machinarch incident verify` against the local bundle directory.

Choose review state, classification, suspected subsystem and confidence. A handoff note has a 500-character limit. A successful edit appends a timestamped revision, up to 32 entries per bundle, while retaining compatibility with earlier reviews. Reconnect and select the saved case after a seek or server restart. **Evidence identity** shows the manifest digest, session, generation and format.

Choose **Download printable HTML** from a verified saved case. Open the downloaded file locally and use Print or Save as PDF in the browser. The self-contained report includes the saved review revision, source clock, confirmation measurements, score trace and evidence identity. It labels annotated fault onset as unestablished by the bundle. Keep the original bundle for `machinarch incident verify`; the HTML does not replace it.

The local review store keeps the latest disposition and note for up to 32 distinct bundles under the configured work directory. Copy both the exports and the review store when preserving this workspace with the service stopped. If another operator saves first, read your draft and choose **Discard draft and load latest review** before editing again. A changed manifest prevents a note from being attached to different evidence. A review describes operator handling. Detector scores and contributions retain their original interpretation.

## Build the wheel

After `npm --prefix workstation run build`, Vite output is staged into the ignored `src/machinarch/workstation_dist/` package directory. The build inventory covers only content-named JavaScript, CSS, original brand SVGs and local WOFF2 fonts. Build the distribution after generating assets.

```sh
uv build --no-build-isolation
UV_PROJECT_ENVIRONMENT=.package-env uv sync --locked --no-dev --no-install-project
uv pip install --python .package-env --no-deps dist/*.whl
```

The isolated wheel can serve the built application without Node or a source checkout. Give the CLI a local `machinarch.toml` and the desired input and run directories. The wheel built without Node assets retains the M4 API. Source-only Python checks continue on Linux, macOS and Windows.

IBM Plex Sans and IBM Plex Mono are local Latin WOFF2 builds from the locked Fontsource packages. The new geometric identity uses the approved `assets/brand-v2/` SVGs. Alabaster Slate and Control-Room Dark share semantic plot, quality and anomaly colors.

## Troubleshooting and verification

- A rejected credential means the entered value may belong to a prior server. Read the current private file printed by the active process.
- An unavailable engine means the loopback process may have stopped or the browser is using the wrong authority. Use exactly the literal loopback host and port printed by the CLI.
- If the engine expires an SSE cursor, the client retrieves the snapshot and retained incidents, clears unrecoverable history, and resumes at the snapshot cursor. Unpaced delivery can exceed browser capacity. Use a paced speed when continuous visual inspection is required.
- Chromium is the tested browser. The frontend Playwright job runs on Linux against the installed production wheel and isolated synthetic fixtures. The Python matrix remains cross-platform. Browser verification does not download MetroPT-3 or create production models in CI.

Developers can run `npm --prefix workstation run types:generate` after changing the committed OpenAPI contract. The focused verification workflow runs type checking, lint, Vitest, production build, npm audit, and real loopback Playwright tests. Run the separate accepted-artifact browser screenshots using `M5_ACCEPTED_CHECKOUT`, `M5_VISUAL_DIR`, and `M5_TEST_PYTHON` with the Playwright configuration. These measurements and screenshots stay local.

The release includes a tested wheel workflow with no Node runtime requirement. [Release installation](install.md)

For a 1.1.0 installation or rollback, follow the [upgrade procedure](candidate.md). The [recorded example](presentation.md) uses a fixed Synthetic PCA excerpt. It does not attach to the local service.
