# Classical detector evaluation

The accepted classical and temporal protocols are described below. The separate V1 profile-bound experiment, full-trace metrics and secondary dataset results are in [equipment detector validation](equipment-validation.md).

## Frozen protocol

[Protocol v1](../src/machinarch/learning/protocol-v1.json) was committed before detector scoring. MetroPT-3 uses half-open source-clock partitions. The first calendar month follows the provider's training guidance. The next three months give a separate validation partition containing the first two documented intervals. The remaining rows contain the later two intervals and form the held-out test partition. Those facts set the boundaries without inspecting detector performance. [UCI dataset and guidance](https://archive.ics.uci.edu/dataset/791/metropt+3+dataset)

| Partition | Inclusive boundary | Exclusive boundary | State begins |
| --- | --- | --- | --- |
| Train | 2020-02-01 00:00:00 | 2020-03-01 00:00:00 | At the first observation |
| Validation | 2020-03-01 00:00:00 | 2020-06-01 00:00:00 | 2020-03-01 00:04:00 |
| Test | 2020-06-01 00:00:00 | 2020-09-02 00:00:00 | 2020-06-01 00:04:00 |

A partition resets clock, buffer, valve, and alarm state. The 240 s embargo exceeds the longest scoring dependency of 12 prior samples at the maximum tolerated training-calibrated delta of 15 s for the measured 10 s cadence. A cadence requiring a longer dependency is rejected. The diagnostic flatline streak resets at every boundary and is excluded from scoring. The report records source ordinals, clock boundaries, logical input hashes, coverage, and per-reason exclusions.

The positive-delta mode is fitted exclusively from training clocks, with ties choosing the shorter interval. A feature gap is a positive delta greater than 1.5 times that cadence. M2 recomputes those boundaries, flatlines, duplicate and ordering checks, and valve regimes from its own chronological stream. The M1 whole-file gap, flatline, duplicate, regression and regime columns remain ingestion evidence. Only current measurements, their quality codes, timestamp and acquisition identity feed the model path. Validation and test observations cannot enter training reservoirs. Tests change the two future partitions and compare causal features, preprocessing samples, and the fitted numeric state of all four detectors.

Training uses eligible early data without assuming every unlabeled observation is healthy. Undocumented machine anomalies or gradual changes may contaminate training. Regime-specific reservoirs use seeded uniform sampling of up to 12,000 rows per regime. A regime needs at least 128 eligible training rows. Loaded and off or offloaded have separate parameters. Unknown and transition observations remain unscorable. Neither model hyperparameters nor regime rules are selected using test data. Protocol v1 fixes all model hyperparameters up front and calibrates alarm thresholds on validation.

## Features

The 34 ordered features comprise seven current analog measurements and their first differences, 12 trailing mean, population standard deviation, minimum and maximum values on TP3, oil temperature and motor current, three prior-history EWMA levels on the same channels, two pressure differentials (TP2 minus TP3 and TP3 minus reservoir pressure, both in bar), the two normalized valve bits and elapsed seconds since an observed unambiguous valve state change. Elapsed time saturates at the nominal 12-sample horizon. An unknown change time uses that saturation value.

The rolling window includes the current sample and the previous eleven observations. The score needs twelve prior observations for the finite-history EWMA. Its normalized weights are proportional to `(1 - α)^age` with `α = 0.25`. Current readings are scored before they enter that history. The ring buffer has fixed capacity. Gaps, malformed inputs, duplicate clocks, clock regressions and source-order reversals clear state. Missing or invalid essential inputs produce null scores with reasons. Values outside the purely numerical transform domain (absolute value above 10¹² in input units) are treated as unscorable. This is a computation guard. Analog flatline observations remain eligible when the other checks pass, with a separate suspicion bitmask. The same extractor gives equivalent incremental and batched vectors at absolute tolerance 10⁻¹².

## Detector scores

All scores increase with unusual behavior. Contributions indicate mathematical terms in a detector score. They supply no causal diagnoses or failure probabilities.

| Detector | Fit and score |
| --- | --- |
| Robust MAD | Fit coordinate medians and scales `max(1.4826 × MAD, 0.05 × training SD, 10⁻⁶)` per regime. Take the mean of the top quarter of absolute standardized deviations. Each coordinate deviation can be returned. |
| EWMA | Fit robust scale and center for prior-EWMA innovations on the seven analog channels. Take the top-quarter mean of the larger of absolute standardized innovation and half of the training-anchored analog level deviation. Finite history admits every eligible reading, including an alarming reading. The anchor can retain sensitivity when the recent history adapts to a sustained shift. |
| PCA | Center and scale on training, with a standard deviation floor of 10⁻⁶. Fit up to six full-SVD components per regime. Sum squared standardized reconstruction residuals, and expose the coordinate terms. |
| Isolation Forest | Fit 32 seeded trees per regime with up to 256 samples per tree, full feature sampling, and no bootstrap. Depth is bounded by the ceiling of log₂(sample count). The score is `2^(-mean path / c(sample count))` using scikit-learn's average path-length definition. Use float32 splits and numerical state only for inference. No native attribution is exposed. |
| Constant and seeded random | References use 0 and a seeded uniform score keyed by source ordinal. They share the model eligibility and alarm protocol. |

The Isolation Forest implementation compares its positive scores against negated scikit-learn scores at absolute tolerance 10⁻¹², including fixed-seed probes, zeros and sampled training values. Model export and reload are checked on the same probes. Feature or detector ineligibility produces a null score and a reason.

## Alarms and metrics

Validation scores define eight fixed quantile candidates. Choose the lowest candidate whose observed alarm rate meets the configured budget, 8 incidents per 24 hours of eligible observed exposure by default. Exposure counts nominal equally spaced samples and caps shorter observed intervals at their durations. Ineligible intervals and large gaps do not accrue wall-clock exposure. If no candidate fits, alarms are disabled and the run records the reason. The local test ledger binds a dataset and detector to the first frozen numeric model, threshold and alarm policy. A changed policy cannot be evaluated in the same registry after the test is claimed.

The default alarm needs at least three consecutive exceedances and 20 s of high-threshold dwell. Its start is the confirmation time. The lower hysteresis threshold is 85% of the high threshold. Within eligible continuous observations, merge incidents within 30 s and suppress separate incidents inside a 60 s cooldown. Gaps and unscorable rows break incidents and reset this state. Reports include each detector's score coverage, per-regime coverage and incident counts, and common-coverage comparisons with the original frozen thresholds. Validation reports list the candidate alarm rates and, where label semantics permit, conditional or synthetic event overlap.

MetroPT-3's published clock basis and interval endpoint semantics remain unresolved. Authoritative event metrics, conventional pointwise PR metrics, and VUS-PR are unavailable for MetroPT-3. Unlabeled intervals remain unknown. The explicitly optional `--exploratory-source-clock` uses `metropt3-same-source-civil-clock-inclusive-end-minute-v1`. It treats clocks as compatible civil readings and extends the published end minute by one minute into a half-open interval. All resulting event matches, misses, latencies and outside-interval alarm counts are conditional. An outside-interval alarm has unknown truth status. Original annotation metadata stays unchanged. [UCI failure reports](https://archive.ics.uci.edu/dataset/791/metropt+3+dataset)

The synthetic benchmark uses separate seeds 1701, 2867 and 4733, 4,800 observations per partition and a 10 s interval. Its simulated compressor changes valve regime normally and has coupled pressure, temperature and current. Synthetic validation and test include pressure deviation, relationship change, gradual degradation, and oscillation events. The feature engine never receives the event labels, scenario names or seeds. Reports use reliable labels to compute event recall and latency, pointwise precision and recall, and trapezoidal PR-AUC on scored rows. Matching is chronological and one-to-one. A short alarm confirmed after an event's end does not match it.

Full synthetic VUS-PR is unavailable across unscorable interruptions. The fixed test slice at indices 550 through 699 is contiguous and contains positive and negative truth labels. VUS-PR for that slice uses a maximum buffer of 12 rows. The BSD-3-Clause aeon v1.5.0 PR implementation is vendored at commit `e5c37bb0a54950b552df33546c47510fffa0752b`. It reproduces the upstream value 0.7493254559 to 10 decimal places and the perfect-ranking zero-buffer example. The wrapper enforces regular complete scoring, both labels and finite inputs. [aeon VUS-PR documentation](https://www.aeon-toolkit.org/en/v1.5.0/api_reference/auto_generated/aeon.benchmarking.metrics.anomaly_detection.range_pr_vus_score.html) · [Vendored license](../src/machinarch/learning/LICENSE.aeon.txt)

M2 reports observed alarm frequency and conditional or synthetic detection evidence. Point-adjusted F1 is excluded. No detector is guaranteed to outperform another.

## M3 temporal experiment

The [M3 protocol](../src/machinarch/neural/experiment-v1.json) was frozen in commit `6140d85da8f9471282d3fae55d8930a563b84947` before held-out evaluation. The accepted M2 protocol and scored runs remain unchanged. The MetroPT-3 comparison and the original synthetic comparison revisit previously examined data. The fresh synthetic test holds the M2 generator and event schedule fixed and changes the test seed to 91027. This tests another realization of the process generator. It supplies no evidence of new real-world generalization.

The input is a 12 × 9 trailing array of seven raw analog measurements and the two physical valve bits. The shared feature engine handles duplicates, clocks, gaps, partition boundaries, valve changes, and warm-up. It waits for the same 12 prior observations required by M2. Histories retain observed binary valve pairs, including ambiguous pairs as distinct inputs. The current unknown or transitioning state produces no score. The two supported current regimes share one model conditioned on the explicit valve bits. Analog channels are population-standardized on fit windows, with a scale floor of 0.001. Constant channels remain represented and can contribute residuals if they later change.

For a time step `t`, each convolution reads only `t` and earlier activations. Left padding is `(kernel − 1) × dilation` with no right padding. The encoder uses ReLU convolutions 9→12 and 12→12 with kernel 3 and dilation 1 and 2. A linear pointwise convolution projects 12→4 into the latent state. The decoder uses a ReLU convolution 4→12 with kernel 3 and dilation 1, then a pointwise 12→7 projection. The 1,079 trainable parameters have a nine-step receptive field. Every decoder input depends on the four-channel bottleneck. The loss and score are the mean squared endpoint reconstruction error across the seven standardized analog channels. The score API exposes the seven squared residuals as contributions. A sufficiently flexible autoencoder may also reconstruct anomalous input well.

AdamW uses learning rate 0.001, weight decay 0.0001, batch size at most 128, gradient norm clipping at 5, and a maximum of eight epochs. The chronological monitor starts after February 24 00:00:00 in MetroPT-3 and after 10:40:00 on the synthetic training day, with a 240 s embargo in both cases. The fit side alone determines cadence and normalization. Fit and monitor each use per-regime seeded reservoirs, capped at 4,000 fit and 1,500 monitor windows. Both need 128 windows to support a regime. Monitor loss never updates the optimizer. Select the earliest epoch at the minimum observed monitor loss, with patience two for improvements greater than 0.0001. A failed loss, gradient, or deadline check aborts the model rather than silently dropping a seed. Seeds 1749, 3253 and 8123 are all reported, with 1749 designated primary in advance. Early unlabeled train observations can contain undocumented faults.

Validation calibration preserves the M2 budget of eight incidents per eligible observed day and the accepted persistence, minimum duration, hysteresis, merging, cooldown and gap rules. Windows that score poorly under a ranking metric can still produce incidents, and strong ranking does not establish timely alarm confirmation. Frozen cutoffs are reused on the fresh synthetic case. CPU PyTorch uses one thread and deterministic algorithms where supported. MPS is opt-in and can differ numerically or in repeatability. Peak process RSS includes allocations outside PyTorch. The model-start timing records validated weight load plus the first inference in an initialized process. Single-window and full-batch medians include normalization and moving output to CPU.

### Additional metrics

Average precision is scikit-learn's recall-increment-weighted precision. Trapezoidal PR-AUC integrates between curve points and is reported separately. The M2 constant reference's 0.532 trapezoidal area comes from tied scores and the curve endpoint convention. Its average precision equals the scored positive prevalence. VUS-PR continues to use only the frozen contiguous 150-row synthetic slice and the pinned aeon implementation. Its constant-score result of zero follows upstream. Machinarch suppresses the upstream warning and reports the result explicitly. [aeon pinned VUS source](https://github.com/aeon-toolkit/aeon/blob/e5c37bb0a54950b552df33546c47510fffa0752b/aeon/benchmarking/metrics/anomaly_detection/_vus_metrics.py#L312)

M3 reports per-event observed and scored rows, signed times of pre-existing overlapping alarms, new post-onset activations, and separate miss and unscorable states. The legacy overlap calculation is kept under its own name. MetroPT-3 event reports are conditional on the explicit source-clock assumption and clock and endpoint evidence remains unresolved. Average precision and positive prevalence are withheld for MetroPT-3. Synthetic cases have reliable generator labels and remain separate.

### Recorded CPU comparison

The Apple M2 run used code commit `94af805bbbdda610b49e925007ceb2c789e3ae49`.
Common coverage was 640,028 of 660,116 rows for MetroPT-3 and 4,745 of 4,800 for each synthetic case.
The MetroPT-3 counts below are conditional source-local post-onset detections across two documented intervals.
Synthetic detection counts are post-onset matches across four labeled events.

| Model | MetroPT-3 incidents/day | MetroPT-3 conditional detections | Original synthetic AP | Original detections | Fresh synthetic AP | Fresh detections |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| MAD | 0.272 | 1/2 | 0.298 | 0/4 | 0.296 | 0/4 |
| EWMA | 9.433 | 0/2 | 0.338 | 0/4 | 0.337 | 0/4 |
| PCA | 1.184 | 2/2 | 0.747 | 1/4 | 0.739 | 1/4 |
| Isolation Forest | 1.062 | 1/2 | 0.318 | 0/4 | 0.308 | 0/4 |
| Constant | 0.000 | 0/2 | 0.063 | 0/4 | 0.063 | 0/4 |
| Seeded random | 5.881 | 2/2 | 0.065 | 0/4 | 0.065 | 0/4 |
| TCN 1749 | 0.136 | 1/2 | 0.943 | 2/4 | 0.937 | 2/4 |
| TCN 3253 | 0.136 | 1/2 | 0.939 | 2/4 | 0.934 | 2/4 |
| TCN 8123 | 0.123 | 1/2 | 0.939 | 2/4 | 0.939 | 2/4 |

All six neural fits selected epoch 8. Each MetroPT-3 fit sampled 4,000 windows per regime and each internal monitor sampled 1,500 per regime.
All three neural seeds matched one conditional MetroPT-3 event, while PCA matched both. Each neural seed detected two of the four events in each synthetic case.
Isolation Forest exceeded the primary TCN on frozen-slice VUS-PR in both synthetic cases.
The complete local reports retain each seed's training trace, validation candidates, test incident times, per-regime results, common-coverage comparisons, and execution measurements.

## M4 online and offline parity

M4 scores the verified original test partition using the accepted artifacts, train-fitted cadence, embargo, eligibility, and validation thresholds. It compares source rows, clocks, regimes, flatline masks, eligibility and reason codes exactly. Floating-point comparison uses absolute and relative tolerances of `1e-10` and `1e-12` for classical scores and contributions, and `2e-6` and `2e-5` for neural scores and contributions to allow float32 kernel differences. Threshold decisions and finalized incidents use exact comparison. The controller keeps the accepted canonical scoring block size independent of playback speed. Seek reconstructs a prefix through the same feature and incident engines.

On the Apple M2 MacBook Air, each CPU detector replayed 660,116 frozen test rows. Each scored 640,028 rows and marked 20,088 unavailable, with zero inference failures. All five matched accepted scores bit for bit and reproduced the projected logical digest. TCN also matched exactly at 512 source rows per block. On the 4,800-row original synthetic test under explicit MPS, the maximum score difference versus saved CPU output was `8.28e-7`. The device-specific digest differed. All discrete values, threshold decisions and two finalized incidents agreed.

| Detector | Matching finalized incidents | Unpaced CPU rows/s | Peak RSS MiB | Artifact initialization ms |
| --- | ---: | ---: | ---: | ---: |
| MAD | 20 | 22,957 | 431 | 9.1 |
| EWMA | 693 | 22,607 | 411 | 9.3 |
| PCA | 87 | 22,282 | 440 | 8.1 |
| Isolation Forest | 78 | 21,547 | 426 | 12.8 |
| TCN, seed 1749 | 10 | 19,701 | 359 | 10.2 |

The unpaced table measures the complete test partition through the core cursor, including feature calculation and incident aggregation. Startup and the separate offline comparison pass are excluded. Artifact initialization measures validated model loading in an initialized process. The full normalized read reproduced the M1 digest across 1,516,948 rows at 145,040 rows/s. TCN CPU inference medians were 0.068 ms for one window and 4.41 ms for 256 windows, including normalization. Validated TCN model load plus first inference took 17.29 ms.

The sustained 660,116-row loopback TCN replay took 58.85 s with 455 MiB peak RSS. Mean processing latency was 0.088 ms per row, including inference, diagnostics and event journaling. In eight loopback step-to-SSE trials, the first frame took 192 ms and warm frames took 1.0 to 2.3 ms. Reconnection resumed at the exact cursor in all eight trials. A client that withheld reads received an explicit resynchronization event, an expired cursor returned HTTP 409, and the shared journal peaked at 256 events. Seek reconstruction took 15.52 s to position 330,000 and 5.44 s backward to position 100,000. An exported three-row incident bundle passed integrity verification in 7.8 kB, with 0.47 s generation and response time. A repeat completed in 55.99 s and reproduced the delivery digest. In 69 process RSS samples, the maximum was 432 MiB and the final sample was 331 MiB. The journal again peaked at 256 events. These single-machine timings describe the measured runs.

The training-derived score PSI on the final 512 scored values was 1.893 for loaded operation and 0.104 for off or offloaded operation. The diagnostic describes differences from the training score distribution among observations in that regime. Score drift, physical feature drift and telemetry quality are presented separately. The local verification matched 69 saved model metadata, score and report manifests, neural weights, comparisons and held-out ledger files before and after replay.

MetroPT-3 annotation alignment remains unresolved. M4 checks equivalence to the saved decisions and reports. Authoritative detection accuracy remains unavailable. [Streaming protocol and reproduction commands](streaming.md)

The 0.1.0 release checks saved artifacts and selected parity runs without refitting accepted models or changing thresholds. [Release verification](release-verification.md)

## Frozen score audit for 1.1.0rc1

The accepted seed-1749 Synthetic cutoff was 1.41003346. On seeds 4733 and 91027 the relationship-change peaks were 0.95747 and 0.94144. Oscillation peaks exceeded the cutoff but the longest consecutive runs above it lasted only two readings. The policy requires at least three readings and 20 seconds. Each of these intervals was fully scored. The pressure deviation confirmed after 20 seconds in both realizations. Gradual degradation confirmed after 670 and 690 seconds.

The separate dynamic model scored zero of the 60 relationship-change readings on either realization. Its original MetroPT-3 experiment scored zero of 17,315 observations in the third documented interval and 36 of 1,627 in the fourth. The two experiments have different conditioning, normalization, coverage and cutoffs. These observations cannot isolate the effect of the reconstruction objective. No model, threshold, event boundary or default changed. See the [reproduction procedure](candidate.md).

Version 1.1.0 preserves the frozen models, thresholds and score arithmetic in this audit. The [release qualification guide](candidate.md) separates these historical evaluations from stream parity checks.
