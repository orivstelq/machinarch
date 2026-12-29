"""Audit retained score files and summary arithmetic without fitting or calibrating."""

import json
import sys
from itertools import groupby
from math import isclose
from pathlib import Path
from statistics import mean

import numpy as np
from sklearn.metrics import average_precision_score

from machinarch.learning.detectors import DetectorId
from machinarch.learning.pipeline import read_scores
from machinarch.learning.protocol import frozen_protocol
from machinarch.learning.synthetic import events
from machinarch.neural.runs import inspect, read_scored
from machinarch.streaming.registry import DEFAULT_RUNS


def accepted(root, fresh):
    run = DEFAULT_RUNS["synthetic", DetectorId.TCN]
    folder = root / "runs" / run
    details = inspect(root / "runs", run)
    subset = "evaluation-fresh" if fresh else "evaluation"
    report = details[subset]
    alarms = json.loads((folder / subset / "incidents.json").read_text())
    source, manifest, _ = read_scored(folder, fresh)
    scores = read_scores(source / "test", manifest, [DetectorId.TCN])
    v = scores.values[DetectorId.TCN]
    good = np.isfinite(v)
    truth = np.zeros(len(v), dtype=bool)
    threshold = details["calibration"]["threshold"]
    by_event = {}
    remaining = {a["start"] for a in alarms}
    for event in events(frozen_protocol(), "test"):
        within = (event.start <= scores.clocks) & (scores.clocks < event.end)
        truth |= within
        hits = sorted(t for t in remaining if event.start <= t < event.end)
        if hits:
            remaining.remove(hits[0])
        span = v[within]
        by_event[event.label] = {
            "scored": int(np.isfinite(span).sum()),
            "observed": len(span),
            "delay_s": hits[0] - event.start if hits else None,
            "longest_strict_high_rows": max(
                (sum(1 for _ in g) for high, g in groupby(span > threshold) if high), default=0
            ),
            "peak": float(np.nanmax(span)),
        }
    ap = float(average_precision_score(truth[good], v[good]))
    assert isclose(ap, report["metrics"]["average_precision"])
    assert (
        sum(x["delay_s"] is not None for x in by_event.values())
        == report["metrics"]["new_post_onset_confirmations"]
    )
    assert good.sum() == report["scored_rows"] and len(alarms) == report["incidents"]
    assert isclose(len(alarms) / report["observed_days"], report["incidents_per_observed_day"])
    return dict(
        run=run,
        score_digest=manifest.logical_score_sha256,
        ap=ap,
        events=by_event,
        threshold=threshold,
    )


def check_report(folder):
    d = json.loads((folder / "evaluation/report.json").read_text())
    result = {}
    for partition, models in d["scores"].items():
        rows = {}
        for model, r in models.items():
            assert (
                r["common_coverage"].get("scored", r["common_coverage"].get("scored_cycles"))
                == d["performance"][partition]["common_rows"]
            )
            if "cycles" in r:
                engines = r["engines"]
                for key in ("cycles", "scored_cycles"):
                    assert sum(e[key] for e in engines) == r[key]
                exceedances = sum(e["exceedances"] for e in engines)
                assert isclose(
                    100 * exceedances / r["scored_cycles"],
                    r["threshold_exceedances_per_100_scored_cycles"],
                )
                total, scored = r["cycles"], r["scored_cycles"]
            else:
                traces = r["traces"]
                total = sum(t["rows"] for t in traces)
                scored = sum(t["scored"] for t in traces)
                assert (total, scored) == (r["rows"], r["scored"])
                assert sum(len(t["events"]) for t in traces) == r["events"]
                assert (
                    sum(e["delay_seconds"] is not None for t in traces for e in t["events"])
                    == r["confirmations"]
                )
                count = sum(len(t["incidents"]) for t in traces)
                assert count == r["incident_count"]
                assert isclose(
                    count / sum(t["observed_days"] for t in traces), r["incidents_per_observed_day"]
                )
                aps = [
                    t["scored_average_precision"]
                    for t in traces
                    if t.get("scored_average_precision") is not None
                ]
                if aps:
                    assert isclose(mean(aps), r["scored_average_precision"])
                if r["truth"] == "conditional_source_clock":
                    assert (
                        r["known_false_alarms_per_observed_day"] is None
                        and r["event_precision"] is None
                    )
            assert isclose(scored / total, r["score_coverage"])
            assert scored + sum(r["exclusions"].values()) == total
            rows[model] = {
                k: r.get(k)
                for k in (
                    "score_coverage",
                    "confirmations",
                    "events",
                    "scored_average_precision",
                    "incidents_per_observed_day",
                    "threshold_exceedances_per_100_scored_cycles",
                )
            }
            rows[model]["common_ap"] = r["common_coverage"].get("scored_average_precision")
            rows[model]["cutoff"] = d["fit"]["models"][model]["calibration"]["threshold"]
        result[partition] = rows
    return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    root = Path(sys.argv[1]).resolve()
    datasets = ["synthetic", "metropt3", "skab", "fd002", "fd004"]
    print(
        json.dumps(
            dict(
                accepted=[accepted(root, fresh) for fresh in (False, True)],
                equipment={
                    name: check_report(root / "artifacts/equipment-validation-v1" / name)
                    for name in datasets
                },
            ),
            indent=2,
        )
    )
