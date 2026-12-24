# Dataset governance

For importing your own CSV or Parquet data, see [Local equipment and datasets](equipment.md).

## MetroPT-3

Primary benchmark. The UCI release contains multivariate readings from an operating train compressor. Cite Narjes Davari, Bruno Veloso, Rita Ribeiro and Joao Gama, *MetroPT-3 Dataset*, UCI Machine Learning Repository, DOI 10.24432/C5VW3R. The dataset is CC BY 4.0. Retain attribution, link to the license, and identify modifications in any derived material. The accompanying paper describes a related MetroPT release. Keep its data and labels distinct from the UCI release. [UCI dataset and citation](https://archive.ics.uci.edu/dataset/791/metropt+3+dataset) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [Related MetroPT paper](https://doi.org/10.1038/s41597-022-01877-3)

UCI documents four air-leak intervals. The table below transcribes their endpoints using unzoned source times and assigns local identifiers.

| Event | Start | End |
| --- | --- | --- |
| 1 | 2020-04-18 00:00 | 2020-04-18 23:59 |
| 2 | 2020-05-29 23:30 | 2020-05-30 06:00 |
| 3 | 2020-06-05 10:00 | 2020-06-07 14:30 |
| 4 | 2020-07-15 14:30 | 2020-07-15 19:00 |

The source repeats report identifier 1. The second interval's maintenance note says April 30, earlier than its May failure interval. Keep the original note and flag it as unresolved. UCI describes onboard logging at 1 Hz and separately lists 0.1 Hz in its attribute notes. Measure observed timestamp deltas in the exact imported file, including gaps, duplicates and reversals, before recording a cadence. The published intervals do not establish a timezone. Preserve raw timestamps, document an evidence-backed mapping and its endpoint convention before aligning annotations, and keep ambiguous data unscorable. [UCI dataset notes](https://archive.ics.uci.edu/dataset/791/metropt+3+dataset)

These reports give interval bounds for one machine and one documented failure mode. They do not establish an exhaustive negative class, exact onset, or generalization to another machine. Unlabeled periods remain unknown.

## SKAB

Conditional secondary benchmark. Cite Iurii D. Katser and Vyacheslav O. Kozitsin (2020), *Skoltech Anomaly Benchmark (SKAB)*, DOI 10.34740/KAGGLE/DSV/1693952. SKAB comprises physical testbed experiments with induced anomalies and separate annotations for anomalies and change points. Review each experiment's time ordering and boundary semantics before scoring. Report it separately from field telemetry and from generated fixtures. [SKAB repository](https://github.com/waico/SKAB) · [Dataset citation](https://doi.org/10.34740/KAGGLE/DSV/1693952)

The GitHub repository carries GPL-3.0. The CSV data README describes experiments without stating dataset-specific terms. Dataset-specific licensing remains unverified, so SKAB is excluded until the rights holder or authoritative dataset record confirms the terms for the exact artifact. [Repository license](https://github.com/waico/SKAB/blob/master/LICENSE) · [Data README](https://github.com/waico/SKAB/blob/master/data/README.md)

## Integrity procedure

1. Obtain the file from its official source. Keep an immutable local copy outside version control. Record the source URL, acquisition date, release identifiers, license and attribution in a manifest.
2. Record the downloaded filename, byte count and SHA-256 hash. Compare with an authoritative publisher digest if available. If none is available, treat the locally computed digest as a baseline for later drift checks, with provenance established separately.
3. Inspect archive entries before extraction. Reject path traversal and enforce file count, byte and decompression limits. Hash the extracted source files, and verify those digests before subsequent imports.
4. Record column names, row counts, timestamp coverage and ordering, duplicate and gap counts, and alignment with the versioned annotation file. Stop on unexplained drift. Version every normalization decision and its output manifest.

The registry computes digests for the files it acquires. Raw datasets and trained models stay out of Git. Keep MetroPT-3, any later SKAB results, and synthetic results in separately identified outputs. The checked-in synthetic fixture is only for schema and replay checks.

## M1 adapter and acquisition observations

The dataset page's download button was verified against the official HTTPS endpoint used by `dataset fetch`. The archive contains `MetroPT3(AirCompressor).csv` and `Data Description_Metro.pdf`. The CSV has a blank leading index header, then `timestamp` and 15 named channels. The adapter also accepts `index` and `Unnamed: 0` as explicit leading index header variants, an optional UTF-8 BOM, and second-resolution clock text separated by a space or uppercase `T`. The remaining fields and field order must match the observed header, including `DV_eletric`. Units and original field names accompany the report. [UCI download endpoint](https://archive.ics.uci.edu/static/public/791/metropt+3+dataset.zip)

The full imported file has 1,516,948 rows and 15 channels. The PDF reports 15,169,480 points at 1 Hz and the catalog has inconsistent rate descriptions. The delivered CSV has a dominant observed delta of 10 seconds. Its clock strings span 2020-02-01 00:00:00 to 2020-09-01 03:59:50. Preserve them as source-local. The separate annotation manifest retains the original identifiers, local times and maintenance notes. It marks alignment unresolved even if a user elects a clock assumption for the CSV, because the annotations' clock basis and endpoint semantics remain unverified.

### Operating regime evidence

UCI describes `COMP` as active when there is no air intake and `DV_eletric` as active under load. The classifier uses `(COMP, DV_eletric) = (0, 1)` for loaded and `(1, 0)` for off or offloaded. It emits a transition marker on the first observation with a changed, unambiguous pair following another unambiguous pair. That marker identifies an observed state change and does not locate the physical switch inside the interval. Duplicate rows beyond the first, contradicting valve pairs, and unavailable valve measurements are unknown. Neither labels nor future observations drive this classifier. Motor-current values vary with operation and no cutoff has been validated for separating off from offloaded. [UCI variable notes](https://archive.ics.uci.edu/dataset/791/metropt+3+dataset)

Acquisition retains the source archive, CSV, and PDF in an append-only application registry. Hashes establish local integrity relative to that accepted acquisition. Synthetic scenarios use a separate asset identity and report sensor or acquisition corruption without assigning machine-process anomaly labels.

The public Telemetry screenshot is a modified visualization of a small interval from the normalized CC BY 4.0 source. The accompanying screenshot page records the original source, authors, license and transformation. [Screenshot attribution](screenshots.md)
