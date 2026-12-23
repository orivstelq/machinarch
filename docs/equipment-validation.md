# Equipment detector experiment v1

This experiment is separate from both accepted protocols. Its single candidate was fixed before benchmark scoring: 12 observations, causal convolutions with kernel 3 and dilations 1, 2 and 1, 24 hidden channels, an 8-channel bottleneck, and endpoint reconstruction of the ordered profile inputs. CPU seed 1749 is fixed. Epoch selection uses only the internal chronological monitor, with the existing M3 optimizer, patience, budget and first-minimum rule. No performance target determines the candidate, and test outcomes cannot select it. Validation calibration uses the existing eight quantiles, incident policy and observed-exposure budget on clocked data.

Comparators are Constant, seeded random, MAD, EWMA, PCA and Isolation Forest on the same profile inputs, split and pre-gate eligibility. Classical inputs are current levels and one-step differences. EWMA also uses prior-window innovations. PCA keeps at least one residual dimension. All models wait for twelve valid prior rows and reset at gaps, invalid required measurements, clock disorder and equipment regime changes. The TCN consumes the most recent 12 rows including the current observation. A supported TCN regime needs at least 128 independent fit and monitor windows. The training-only OOD gate uses Ledoit–Wolf covariance on standardized current inputs per regime (eigenvalue floor 0.001). Its cutoff is four times the empirical 99.9th percentile of squared training distances, with a floor of one. The gate abstains and reports its coverage cost. Attribution is signed actual minus reconstructed endpoint error in input units.

MetroPT-3 retains the exact accepted February/June split and 240 s embargo and the original nine non-warning inputs. The optional source-clock interpretation is conditional, and unmatched alarms have unknown truth. Synthetic retains the accepted train, internal monitor, validation, original test, and seed-91027 holdout. The holdout has the same generator and fault schedule and has previously been examined for the legacy model. Results on it are a comparison, not evidence of a new process family.

SKAB uses the publisher's [Kaggle v1 dataset](https://doi.org/10.34740/KAGGLE/DSV/1693952), whose [edition metadata](https://www.kaggle.com/api/v1/datasets/view/yuriykatser/skoltech-anomaly-benchmark-skab) declares AGPL-3.0. The GitHub repository's GPL-3.0 badge does not identify the license of these exact bytes. Only the eight observed sensors are model inputs. The normal trial uses its first 75% in acquisition order for fitting and its remainder for the internal monitor; the monitor starts after another 240 s. Validation uses the numerically first third (rounded down) of each fault trial family, and test uses the remaining 24 trials. File lists are fixed from the archive inventory, independently of labels. Each independent trial starts with fresh state. An event is a consecutive positive annotation run in acquisition order; the last positive sample plus nominal 1 s ends the interval. Missing timestamps reset scoring continuity but do not create new labeled onsets. The original `changepoint` column is not equivalent to event onset and does not enter the model. The archive SHA-256 is `f25251d08c21ecdb6654e2df6c54053baaea2c8263de45bfd05c4852eca89592`.

NASA's [official C-MAPSS catalog](https://data.nasa.gov/dataset/cmapss-jet-engine-simulated-data) says “License not specified.” The [official archive](https://data.nasa.gov/docs/legacy/CMAPSSData.zip) readme cites Saxena, Goebel, Simon and Eklund (PHM08) and gives no license grant. The local evaluation used only that archive (SHA-256 `74bef434a34db25c7bf72e668ea4cd52afe5f2cf8e44367c55a82bfd91a5a34f`); CC0 and redistribution rights are unverified. FD002 and FD004 are separate experiments. Early cycles 1–40 from disjoint train-file engines form fit, internal monitor and validation. These cycles are a proxy for early operation; their health has no per-cycle labels. Engine ID modulo five assigns residues 2–4, 1 and 0 respectively. Standardization and six K-means operating-condition centroids use only the three settings from fit engines. The model takes 21 sensors, excludes engine ID, cycle, settings and RUL, and carries causal history across condition changes within an engine. It resets at every engine boundary. Calibration chooses the first fixed quantile allowing at most one exceedance per 100 scored validation cycles. Official test-file engines are opened only after frozen calibration. The reports give coverage and exceedances by engine, cycle and condition. Simulation endpoints do not supply onset truth or elapsed time; event metrics, FAPOD and lead time are withheld.

## Interpretation and metric checks

AD1-style event matching is one-to-one by confirmation within `[onset, end)`, with the lead horizon fixed at zero. Positive delay is confirmation after onset; earlier, already-active alarms are reported separately with signed times. Alarm frequency uses observed scored days; FAPOD counts confirmations outside labeled intervals only where truth is complete. MetroPT-3 reports **unverified** outside-interval alarms/day and conditional detections, and withholds false-alarm precision, affiliation and VUS-PR.

Affiliation integrates event probabilities on independently regular, fully annotated traces. It matched [the reference implementation](https://github.com/ahstat/affiliation-metrics-py/tree/8d8449858096bbade6a6e70848d05c9cc9b846fe) on 100 fixed-seed interval fixtures within absolute `10⁻¹²`. VUS-PR uses the existing pinned aeon calculation over the complete regular trace, with unscored rows tied below every finite score. This explicitly measures abstention as a low rank, not the legacy scored-slice metric. A constant detector can have nonzero full-trace VUS under this convention because scores and abstentions are ranked separately. Report score coverage and scored-row AP alongside it. Irregular traces are not interpolated, concatenated or silently spliced. All SKAB test trials had irregular intervals, so affiliation and full-series VUS-PR were unavailable there. Reports also retain common-coverage comparisons, candidate threshold curves, per-regime counts, and per-event delays and coverage.

## Recorded results

CPU, Apple Silicon; one fixed dynamic candidate. “Confirmations” means new alarms within annotated event windows. The MetroPT-3 column remains conditional and is not a confirmed detection reliability estimate.

| Equipment model | MetroPT-3 confirmations / 2 | Original synthetic confirmations / 4 | Seed-91027 confirmations / 4 | Seed-91027 scored AP | Seed-91027 full VUS-PR | SKAB scored AP |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Constant | 0 | 0 | 0 | 0.066 | 0.535 | 0.353 |
| Seeded random | 2 | 0 | 0 | 0.068 | 0.068 | 0.394 |
| Robust MAD | 1 | 1 | 1 | 0.933 | 0.947 | 0.534 |
| EWMA | 1 | 1 | 1 | 0.754 | 0.801 | 0.691 |
| PCA | 1 | 2 | 2 | 0.781 | 0.795 | 0.652 |
| Isolation Forest | 2 | 1 | 1 | 0.461 | 0.434 | 0.380 |
| Dynamic TCN | 0 | 0 | 0 | 0.753 | 0.435 | 0.409 |

- **Synthetic:** TCN scored 4,389/4,800 seed-91027 rows (91.4%), with one outside-interval alarm at 1.969 per observed day. Affiliation precision/recall was 0.895/0.224; this did not translate into a new event confirmation. None of the 60 relationship-change rows were scorable, and only 20 of 100 gradual-degradation rows were scorable. PCA confirmed two events; its median delay was 225 s and its observed alarm rate was 3.810/day, all inside annotated intervals. The accepted TCN v1 confirmed two seed-91027 events on its own preserved coverage; the new candidate did not improve on it.
- **MetroPT-3:** TCN scored 462,822/660,116 rows (70.1%), with 0.113 unverified alarms/day. Only the off-or-offloaded regime met its fit and internal monitor support requirement. The shared regime resets also limited classical coverage to 75.7%. Isolation Forest and the seeded random reference both matched the two conditional intervals; they also produced 4.378 and 5.598 unverified alarms/day respectively. Two uncertain intervals do not establish discrimination.
- **SKAB:** TCN scored 3,550/27,201 test rows (13.1%); 6,914 structurally eligible test rows were rejected by its OOD gate. The fixed validation operating budget disabled TCN alarms. No comparator confirmed any of the 24 labeled test events at its frozen cutoff. Classical coverage was 38.5%; the regularity requirement excluded all test trials from affiliation and VUS-PR. AP is on each model's scored subset.

| Model | FD002 exceedances / 100 scored cycles | FD004 exceedances / 100 scored cycles |
| --- | ---: | ---: |
| Constant | 0.00 | 0.00 |
| Seeded random | 0.92 | 0.86 |
| Robust MAD | 1.21 | 2.52 |
| EWMA | 1.69 | 4.08 |
| PCA | 0.57 | 7.66 |
| Isolation Forest | 3.92 | 3.82 |
| Dynamic TCN | 7.94 | 6.10 |

FD002 TCN coverage was 90.5% on 33,991 cycles from 259 test engines; FD004 was 92.5% on 41,214 cycles from 248 test engines. TCN exceedances were predominantly after cycle 40 (2,413 of 2,444 on FD002; 2,252 of 2,324 on FD004). This is a shift relative to early-cycle calibration. It does not establish whether or when a real fault occurred.

TCN optimization took 1.18–2.99 s after sampling, with 3,352–4,613 trainable parameters. Supported CPU fits took roughly 0.09–0.13 ms for one window and 8.6–12.6 ms for 256 including inference administration and OOD checks. The seven-model MetroPT-3 test projection took 35.02 s (18.9k input rows/s), with 404.9 MiB process high-water RSS for that evaluation. CPU versus MPS on the seed-91027 trace agreed on 4,389 scored rows, all threshold decisions and incident records; maximum absolute score difference was `1.67×10⁻⁵`. These are machine-local results, not service latency guarantees.

**Decision:** The dynamic candidate remains available for local experimentation. It is not promoted over the accepted shipped detector. The test did not trigger changes to the candidate, fit, cutoffs or alarm selection.

## Reproduce locally

```sh
machinarch equipment benchmark synthetic artifacts/equipment-validation-v1/synthetic
machinarch equipment benchmark metropt3 artifacts/equipment-validation-v1/metropt3
machinarch equipment benchmark skab artifacts/equipment-validation-v1/skab --archive /local/skab-v1.zip
machinarch equipment benchmark cmapss-fd002 artifacts/equipment-validation-v1/fd002 --archive /local/CMAPSSData.zip
machinarch equipment benchmark cmapss-fd004 artifacts/equipment-validation-v1/fd004 --archive /local/CMAPSSData.zip
```

Use new output paths for new fits. `--reuse-fitted` checks the committed local artifact inventory, preserves the frozen validation cutoffs and writes `evaluation-reuse/report.json`. Models and detailed reports are local artifacts. Raw archives, telemetry and weights do not ship with the project. See [equipment scoring](equipment.md#fit-and-score-a-local-model) for a profile-based custom dataset.
