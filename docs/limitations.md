# Known limitations

- Machinarch is observational analytical software. It has not been validated in a real industrial deployment and has no ISA, ISO or industrial safety certification, equipment control, verified failure probabilities, or remaining useful life prediction.
- MetroPT-3 is one primary real-world dataset from one train compressor. It has four documented air-leak intervals with unresolved clock and endpoint alignment. Its real-data event matches are conditional on the explicit source-local assumption. Observed alarms outside reported intervals have unknown truth status.
- The original and fresh synthetic comparisons describe the same generator family. Known injected events support synthetic evaluation. High average precision does not establish detection reliability on industrial equipment.
- The service supports one active replay session. Cold seeks and seeks before the oldest usable checkpoint still reconstruct the full prefix. A nearby seek can also require scoring another complete block.
- Browser history is bounded. Expired SSE cursors trigger reconciliation with current state and an explicit history discontinuity.
- Drift diagnostics compare observed distributions to training references. They are advisory.
- Browser verification covers Chromium and headed Google Chrome. The client uses modern browser features and Canvas rendering.
- CPU is the default. Optional Apple MPS can produce floating-point differences. The verified synthetic comparison retained the same threshold decisions and incidents.
- Model and manifest hashes establish integrity relative to a trusted manifest. They do not establish publisher authenticity.
- HTML reports project verified replay evidence and the saved review revision. The original bundle is the machine-verifiable artifact. Collector incidents have bounded retained history and do not produce persistent case reports.
- Machinarch trademark clearance remains unverified.

[Security and trust model](security.md) · [Evaluation protocol](evaluation.md)

## 1.1.0 upgrade considerations

Old incident-number links need reselection when they lack the originating session or collector identity. Exact model dependencies and a corrected fractional gap boundary may require retaining the prior environment for older evidence. A collector's retained scores can expire before its observations. See the [upgrade and recovery procedure](candidate.md) and the [collector history bounds](intake.md#inspect-a-confirmation).
