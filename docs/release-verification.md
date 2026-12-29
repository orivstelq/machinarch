# Release verification

For 1.1.0, see [upgrade notes, measurements and reproduction](candidate.md). The following record describes the earlier release.

## Machinarch 1.0.0 release candidate verification

The candidate is local on `release/machinarch-v1`, based on the accepted workstation commit `6d36b356b940a160b655b024be4a00b5f9bfd1cd`. It includes the bundled production workstation. The experimental `v0.1.0` tag remains unchanged. No publication or deployment forms part of this verification.

| Frozen evaluation input | SHA-256 |
| --- | --- |
| M2 evaluation protocol | `af4b8e4c6a47597e1ac6efade9e625292ee0e657c514048539fc542dcd60e5fb` |
| M3 neural and comparison protocol | `ba6ac1895a19a244e184ee2841b341a888092de9f57e3c0cc617b4a7efb81c3d` |

## Saved evidence

Verify MetroPT-3 provenance before running queries. The accepted normalized data has 1,516,948 rows and 15 signals. Its canonical replay digest is `9271c5ea817a23e240a97718ce2ca13f0ee4bfa3249f41fb43407c4c49cb61b9`. The SHA-256 of the acquired CSV is a locally established baseline. Authoritative annotation alignment remains unresolved. [Dataset provenance](datasets.md)

Verify a published comparison by loading its existing model artifacts and frozen thresholds. Use `machinarch stream metropt3 --run RUN_ID --detector pca --verify-offline` with a saved PCA run. Substitute the accepted TCN run and `tcn-autoencoder` to repeat the neural comparison. The accepted Apple M2 MacBook Air CPU comparison covers 660,116 MetroPT-3 test rows, including 640,028 scored and 20,088 unscorable rows for each of the five detectors. On that workload, score digests, decisions, unavailable reasons and finalized incidents agreed. Run `machinarch incident verify BUNDLE` to check the contents of a local evidence export against its manifest. [Evaluation](evaluation.md) · [Streaming verification](streaming.md)

## Source and artifact checks

The release review covered acquisition, registry paths, Parquet queries, model deserialization, loopback authentication, static files, browser credential handling, SSE, resource limits and evidence exports. The classical loader now parses the same bounded bytes that it hashes. This prevents it from accepting different bytes reopened from a mutable local path. Numeric arrays and Safetensors load without executing model-supplied code. A trusted local manifest is still required. [Security](security.md)

Check distribution inventories, package notices, lockfiles and the archived production assets. Locally generated registries, model weights, raw telemetry and credentials are outside the distributions. Dependency audits reflect the advisories available at the time they run.

The local gate used CPython 3.12.16, uv, Node.js 24.14.1, npm 11.11.0 and Google Chrome on Apple Silicon. Locked installs, Ruff lint and format, strict Mypy, **221 Pytest**, TypeScript, ESLint, **9 Vitest**, and the production build passed. The generated OpenAPI and TypeScript matched; the installed wheel independently generated the same OpenAPI. Python and npm dependency audits found no known vulnerabilities. The frontend license texts, vendored aeon license and installed Python license metadata were inventoried. Existing Starlette test-client and React Router bundling warnings remain.

**Eight installed-wheel Playwright tests** passed, covering protected loopback access, collector attachment, import, replay recovery, and a restart-safe saved review that opens as standalone printable HTML. Report regressions cover version-1 and version-2 evidence, manifest mismatch, damaged evidence, origin checks, and escaping an operator note. Two browser-exported version-2 bundles (59 and 33 observations) also passed the installed evidence CLI. The extracted-source quickstart trained the deterministic Synthetic PCA demo and the standalone installed-wheel CLI served and authenticated it without a frontend development server.

The accepted seed-1749 CPU TCN reproduced exact offline evidence on Synthetic (4,800 rows; 4,745 scored; two finalized incidents) and MetroPT-3 (660,116 rows; 640,028 scored; ten finalized incidents) in the 1.0.0 wheel. The MetroPT-3 comparison took 44.16 s, including reference comparison, with 345.5 MiB peak process RSS. These are local measurements, independent of the headed browser replay.

**Two headed Chrome checks** passed. They exercised all four modes in both themes at 100% zoom and 1280×800 and 1440×900 viewports, plus Registry at 110%. The browser reported no external application requests or CSP violations. The separate unpaced MetroPT-3 test replay completed all 660,116 observations in 72.54 s from Start to observed completion, retained 2,048 chart rows, and recorded a maximum sampled JavaScript heap of 34.0 MiB. This is sampled JS heap, not total browser memory. [Packaged-app screenshots](screenshots.md). Raw measurement summaries are local under `artifacts/v1-release/`.

The verified candidate is suitable for local observational use and release review. It has no real industrial deployment validation. MetroPT-3 event matches remain conditional, and the dynamic equipment TCN remains experimental and unpromoted.

## Reproduce the release build

Use the [locked installation and build instructions](install.md). The source archive includes the lockfiles, configuration, frontend sources, brand files and API contract. Both the source and wheel install serve the included production assets without Node at runtime. Wheel byte reproducibility is not asserted. [Third-party notices](../THIRD_PARTY_NOTICES.md)

Local archives and `SHA256SUMS` are under `artifacts/v1-release/dist/`. The packaged runtime matched the tested wheel byte for byte. Gitleaks reported no findings in reachable history, the staged change, or the unpacked distributions.
