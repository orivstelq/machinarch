# Product introduction and recorded demonstration

The installed application serves the overview at `http://127.0.0.1:8765/`, the demonstration at `http://127.0.0.1:8765/demo/`, and the original authenticated experience at `http://127.0.0.1:8765/workstation`. The two public pages have separate HTML, styles and scripts and use only an allowlisted set of public assets. Their content security policy disallows fetch connections. They contain no runtime calls to the local engine or remote services.

## Standalone export

From the repository root with the existing locked Node.js and npm toolchain:

```sh
npm --prefix workstation ci
npm --prefix workstation run build:presentation
python3 -m http.server 8766 --bind 127.0.0.1 --directory artifacts/presentation-static
```

Open `http://127.0.0.1:8766/` or `http://127.0.0.1:8766/demo/`. The export is rooted at `/`; it can also be served from the root of an ordinary static file host. It uses same-origin static fonts, screenshots and one recording module. It does not need the Machinarch service, Python application dependencies, or a credential. The **Open Workstation** link points at the default local launch address; its destination requires the local engine. For a custom port, navigate directly to that local service. Technical reference links point to the existing GitHub repository; the local checkout's [installation guide](install.md) is authoritative for this build.

`npm --prefix workstation run build` includes the same presentation in the packaged app while keeping the original workstation build separate. The static export contains neither the workstation client nor any private endpoints or model binaries.

The [GitHub Pages version](https://orivstelq.github.io/machinarch/) uses the same static assets with project-relative links. Build that export with `npm --prefix workstation run build:presentation -- --pages`; output goes to `artifacts/presentation-pages/`. Its workstation link opens the local installation guide.

## Recording provenance

The demo uses 88 consecutive observations from the original Synthetic compressor **test** partition, produced by the accepted CPU PCA run `471e52d9fcb44435a00a6982e70d69c6`. The engine confirmed incident 1 at `2025-01-03T07:08:20+00:00`, source row 12,171. The frozen threshold is `336.086606609221`. The displayed time span is `07:04:10–07:18:40 UTC` at a 10-second source cadence; presentation playback is accelerated. Confirmation is the engine alarm decision, not an annotated physical onset.

The module retains the source clocks and ordinals, three measurements and units, matching validity codes, gap/flatline flags, scores and their availability reasons, operating regime, engine state and finalized incident bounds. The comparison uses the median of valid preceding normal readings available in the excerpt and shows the raw signed change at confirmation. This is observed deviation evidence, not model attribution.

Reproduce from the verified local run (keep the original run directory with its manifests; it is not shipped):

```sh
uv sync --locked
uv run --no-sync machinarch stream synthetic \
  --run 471e52d9fcb44435a00a6982e70d69c6 --detector pca --verify-offline
uv run --no-sync python workstation/scripts/capture_demo.py > /tmp/machinarch-recording.mjs
cmp /tmp/machinarch-recording.mjs workstation/presentation/recording.mjs
```

The capture uses the production replay cursor from the start of the frozen partition and selects the first finalized incident with recorded context. It projects the generated Synthetic observations into the public fixture without including any dataset files, model state, local paths or credentials. Run, manifest and protocol fingerprints are shown under **Recording provenance**. Screenshots depict Synthetic data or a generated pump fixture; no third-party dataset is distributed with the presentation.

## Presentation references

Foxglove and PlotJuggler place recorded-example access near the introduction. Siemens Senseye and AVEVA PI Vision explain the engineering problem before listing capabilities. DewesoftX shows the acquisition and analysis workflow through actual product imagery. ibaAnalyzer's indexed product and application descriptions emphasize measured traces, events and trends; the product page itself returned a challenge. Machinarch uses those presentation patterns with its own screenshots, copy and geometric identity.

## Historical 1.0 verification artifacts

The original opening page cited the V1.0.0 engineering baseline's 240 tests: 221 Pytest, 9 Vitest, 8 installed-wheel Playwright, and 2 headed Chrome checks. It labels the 660,116-row result as a local replay benchmark.

The candidate's 23 original packaged workstation shell, asset and notice files are byte-identical. An A/B capture with the same verified runs, saved bundle and layouts in Chrome at 100% zoom produced seven identical screenshots. Dark Registry differed at four of 1,584,000 pixels with no visible layout change. The presentation theme setting is separate from the workstation's.

The four new Chrome PNGs and the comparison digests are saved under `artifacts/presentation-screenshots/`: `opening-page.png`, `opening-mobile.png`, `demo-initial.png`, `demo-incident.png`, and `workstation-comparison.json`. Rebuilt local archives and `SHA256SUMS` are in `artifacts/presentation-release/`, separate from the engineering baseline archives.
