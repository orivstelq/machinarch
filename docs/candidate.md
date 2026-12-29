# Machinarch 1.1.0 qualification

The public baseline is [v1.0.0](https://github.com/orivstelq/machinarch/releases/tag/v1.0.0), commit `24c18844238ead8a4ea88310cd5ab8a35d6d1873`. The minor version adds an optional collector query and profile-local bounds. Existing sampling routes, SQLite files, evidence versions and accepted model protocols remain in place. The [earlier release verification](release-verification.md) describes historical runs.

## Review before upgrading

Keep prior installations, model manifests, data and exports. Stop the service and preserve the complete workspace before changing versions. [Profile compatibility](equipment.md#clock-and-model-compatibility-in-110) explains when a fit cannot carry forward. Use separate run and work directories for 1.1.0 artifacts. To return to 1.0.0, stop 1.1.0, reopen the prior environment and original workspace, and verify the source manifests and exported bundles again. Older software does not automatically accept models produced by a newer version.

## Repeat the checks

Follow [installation](install.md) and run the existing Python and workstation gates. Generate OpenAPI into a new file and compare with `docs/openapi.json`. Regenerate the TypeScript declarations and check for changes. Build the frontend before packaging. Use a new output directory for each build.

Run the following from the source root using each installed wheel in turn. Set `REGISTRY` to an absolute, non-symlink checkout containing the original data, runs and equipment reports. The scripts require the corresponding local evidence. They never acquire data or write to the input registry.

```sh
python qualification/measure.py "$REGISTRY"
python qualification/verify_frozen.py "$REGISTRY"
machinarch dataset verify metropt3 --data-dir "$REGISTRY/data"
for dataset in synthetic metropt3; do
  for detector in mad ewma pca isolation-forest tcn-autoencoder; do
    machinarch stream "$dataset" --detector "$detector" --verify-offline \
      --data-dir "$REGISTRY/data" --runs-dir "$REGISTRY/runs"
  done
done
```

Use fresh processes in alternating wheel order. The pump and collector fixtures each contain 8,192 rows. Ingestion includes verification before publication. The 256-row query follows a separate full check. Collector timing includes batch acceptance, finalization and commit, excluding sample construction and HTTP. Compare the first and last 64 batches. The SQLite progress callback counts approximate hundreds of instructions for equivalent candidate ranges on the same data. The inference probe uses the accepted Synthetic model and its built-in warm-up. The seek sequence uses an empty session, then forward and backward seeks with a step after each. Only the benchmark bypasses the interactive rate limiter. RSS is cumulative process high-water memory.

The frozen verifier recomputes Synthetic average precision and confirmation counts from saved scores and incidents. It cross-checks equipment summary arithmetic against trace and engine records. It cannot recreate individual equipment predictions from aggregate reports. No calibration or held-out selection runs here.

For Chrome, set `M5_TEST_PYTHON` to the wheel interpreter and `M5_BROWSER_CHANNEL=chrome`. Run `npm --prefix workstation run e2e`. Build the separate static presentation with `npm --prefix workstation run build:presentation` and repeat with `PRESENTATION_STATIC=1`. The headed fixture additionally uses `M4_HEADED=1`, `M5_ACCEPTED_CHECKOUT`, `M5_VISUAL_DIR`, an empty `M5_E2E_DIRECTORY` beside the equipment reports, and `M4_DATA_ROOT` containing the verified normalized MetroPT-3 registry and a generated Bench pump. Never point the browser test work directory at a real collector or review store.

This is a local observational workstation. No deployment, device actuation, safety certification or performance guarantee is implied.

## Evidence behind the release

The following measurements compare 1.0.0 with 1.1.0rc1 at `dcc2e3e2a3a7a7f66e9ec858f62f99a9ff34c7a1` on an Apple M2 with 8 GB of memory. Local synthetic ingestion and seek values are medians of four fresh-process pairs in alternating order. Late commits use the final 64 batches. Each process contributes its own 95th percentile across 512 commits.

| Measure | 1.0.0 | 1.1.0rc1 |
|---|---:|---:|
| Collector rows/s | 8,258 | 19,541 |
| Late commit median, ms | 2.858 | 0.801 |
| Commit p95, ms | 2.972 | 1.085 |
| CSV rows/s | 75,660 | 74,651 |
| Cold seek to row 4,320, ms | 220.59 | 216.44 |

One Chrome replay per version took 78.54 and 69.29 s for the 660,116-row MetroPT-3 test, with 2,048 chart rows retained and sampled JavaScript heap peaks of 33.67 and 33.87 MiB. Separately, single full TCN comparisons against saved scores recorded peak process RSS of 345.8 and 431.9 MiB. Use fresh paired processes to check memory on the intended machine. The configured query budget does not cap whole-process RSS. These measurements cannot establish sustained capacity or a browser speed guarantee.

The frozen [accepted comparison](evaluation.md) and [equipment study](equipment-validation.md) remain separate. On the original Synthetic trace and the previously examined seed 91027, the accepted TCN confirmed two of four events each with AP 0.9435 and 0.9370. The experimental TCN confirmed none with AP 0.7393 and 0.7530. On MetroPT-3 the corresponding coverage was 96.96% and 70.11%, with 1/2 and 0/2 conditional matches. Both Synthetic traces use the same generator family. No detector was promoted.

## Stable verification

Use the tagged source and both unsigned archives from the [release](https://github.com/orivstelq/machinarch/releases/tag/v1.1.0). The release notes record qualification of the final build. The stable loader also accepts 1.1.0rc1 artifacts when their numerical dependencies and contracts match. Collector review remains bounded. Only verified replay bundles support durable case reports.
