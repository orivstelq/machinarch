![Machinarch](assets/brand-v2/wordmark.svg)

# Machinarch 1.1.0

Machinarch is a local workstation for investigating multichannel machine telemetry. Use it to replay recorded signals, inspect whether an alarm coincided with missing data or a regime change, and hand off an investigation with a printable report and a verifiable evidence bundle.

![Workstation showing a synthetic compressor replay with synchronized traces and cursor diagnostics](docs/images/workstation-alabaster.png)

[All four modes in both themes](docs/screenshots.md)

[Product overview](https://orivstelq.github.io/machinarch/) · [Interactive recorded demo](https://orivstelq.github.io/machinarch/demo/) · [Architecture](docs/architecture.md) · [Recording provenance](docs/presentation.md)

The public demo plays recorded Synthetic telemetry without installing anything. The authenticated workstation runs locally after installation.

- **Workstation:** replay, finalized collector samples and historical ranges; synchronized measurements, score, threshold, regime and quality.
- **Cases:** align retained incidents at detector confirmation, compare observed signal deviations, save a review, and export evidence and printable HTML.
- **Validation:** inspect frozen operating points, held-out results, score coverage and annotated events. An annotated fault onset and an alarm confirmation are separate timestamps.
- **Registry:** import CSV or Parquet with explicit equipment profiles, verify local artifacts, attach an eligible detector to a collector, and compare saved runs.

## Install and run

Download the [1.1.0 release](https://github.com/orivstelq/machinarch/releases/tag/v1.1.0) and follow the [wheel instructions](docs/install.md#wheel-install), or build the tagged source with CPython 3.12, uv, Node.js 24.14.1 and npm 11.11.0.

[Upgrade, performance evidence and qualification procedure](docs/candidate.md)

```sh
uv sync --locked
npm --prefix workstation ci
npm --prefix workstation run build
uv run --no-sync machinarch train synthetic --detector pca
uv run --no-sync machinarch serve --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/workstation`. Paste the credential from the private file named by the server. In **Replay**, select **Synthetic process**, the saved **PCA** run and **Test**. Open replay, choose **Unpaced** and start. Open a retained incident in **Cases**, export its evidence, save a review, then choose **Download printable HTML**. Open that file locally and use the browser's Print command. Verify the corresponding bundle with:

```sh
uv run --no-sync machinarch incident verify artifacts/streaming/exports/BUNDLE_ID
```

Replace `BUNDLE_ID` with the ID shown under Evidence identity. The report is a readable derivative; the original bundle is the verification input. [Wheel installation without Node.js](docs/install.md#wheel-install) · [Workstation guide](docs/workstation.md)

## Data and architecture

```mermaid
flowchart LR
  A[CSV / Parquet] --> B[Profile validation and normalization]
  B --> C[Local Parquet registry]
  C --> D[Deterministic replay]
  E[Loopback HTTP collector] --> F[Finalized event-time records]
  D --> G[Shared causal scoring and alarm policy]
  F --> G
  C --> H[Authenticated workstation]
  G --> H
  H --> I[Verified evidence + local review]
  I --> J[Printable HTML]
```

DuckDB reads bounded Parquet ranges; SQLite stores collector state and case reviews. FastAPI serves the packaged React workstation, versioned API and replay events on the same loopback origin.

| Input | Supported workflow |
| --- | --- |
| Seeded Synthetic compressor | Offline demonstration, replay and collector fixture |
| UCI MetroPT-3 | Verified historical data, replay and conditional civil-clock comparisons |
| Profile-bound CSV / Parquet | Import, verify, query; local CLI fitting and scoring with the identical profile |
| SKAB v1 and NASA C-MAPSS FD002/FD004 | Local benchmark workflows; cycle exceedances for C-MAPSS |

For a live example, use the [synthetic HTTP collector walkthrough](docs/intake.md). To register a pump or another local asset, follow the [equipment profile and import example](docs/equipment.md). Existing replay and live models require compatible compressor inputs, units and cadence.

## Evidence and limitations

The [1.1.0 qualification notes](docs/candidate.md) distinguish paired collector measurements from single browser replays.

The historical 1.0 presentation candidate passed 221 Python tests, 9 frontend unit tests, 9 installed-wheel browser tests, one standalone browser test, and two headed Chrome checks. Its 660,116-observation MetroPT-3 replay completed in 78.35 seconds on the verification machine with 2,048 retained chart rows and 34.3 MiB sampled peak JavaScript heap. These are local verification results.

All five accepted CPU detectors reproduced their saved scores, coverage and finalized incidents across 660,116 frozen MetroPT-3 test observations in the recorded parity check. On the original and fresh Synthetic tests, the accepted seed-1749 TCN recorded 2/4 post-onset matches on each (average precision 0.943 and 0.937); PCA recorded 1/4 on each. The **dynamic equipment TCN is experimental and unpromoted**: it recorded 0/4 on both Synthetic tests and 0/2 conditional MetroPT-3 matches. Validation thresholds are frozen before held-out evaluation. [Evaluation protocol](docs/evaluation.md) · [Equipment results](docs/equipment-validation.md) · [Release measurements](docs/release-verification.md)

MetroPT-3 civil-clock alignment is unresolved and unmatched alarms have unknown truth. SKAB's irregular timing and C-MAPSS's engine-cycle axis limit which metrics are available. No real industrial deployment has validated Machinarch. It provides observational analysis, not equipment control, safety responses, failure guarantees or remaining useful life estimates. It is not certified against ISA, ISO or industrial safety standards.

API access requires a local bearer credential; the server checks the exact loopback authority and mutation intent. The browser keeps the credential in tab memory. Local data, model binaries, reviews and reports are not sent to remote services by the application. [Security model](SECURITY.md) · [Known limitations](docs/limitations.md)

## License and attribution

Machinarch is [Apache-2.0](LICENSE); [third-party notices](THIRD_PARTY_NOTICES.md) cover bundled components. MetroPT-3 is credited to Narjes Davari, Bruno Veloso, Rita Ribeiro and Joao Gama, UCI DOI `10.24432/C5VW3R`, under CC BY 4.0. The SKAB publisher declares AGPL-3.0 for the Kaggle v1 dataset; NASA's official C-MAPSS archive does not specify a dataset license. No dataset is bundled. See [data provenance](docs/datasets.md) and [equipment benchmark sources](docs/equipment-validation.md).
