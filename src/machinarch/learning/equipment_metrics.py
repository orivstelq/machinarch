"""Coverage-aware evaluation on independent time series."""

from array import array
from collections import Counter
from dataclasses import dataclass
from itertools import batched, pairwise
from statistics import median

import numpy as np
from pydantic import JsonValue
from sklearn.metrics import average_precision_score  # type: ignore[import-untyped]

from machinarch.learning.detectors import DetectorId
from machinarch.learning.equipment import (
    BATCH,
    SECOND,
    CausalWindows,
    EquipmentModel,
    Layout,
    Series,
)
from machinarch.learning.metrics import Incident, Timeline, incidents, records
from machinarch.learning.protocol import AlarmPolicy
from machinarch.learning.synthetic import Event
from machinarch.learning.vus_reference import range_pr_vus
from machinarch.telemetry.acquire import DatasetError
from machinarch.telemetry.metropt import MAX_ROWS

type Interval = tuple[float, float]


def _pieces(left: float, right: float, breaks: list[float]) -> list[Interval]:
    return list(pairwise([left, *sorted({x for x in breaks if left < x < right}), right]))


def _min_mean(a: float, b: float, c: float, d: float) -> float:
    """Mean of min of two affine functions with endpoints (a,b) and (c,d)."""
    u, v = sorted((a - c, b - d))
    excess = (u + v) / 2 if u >= 0 else v * v / (2 * (v - u)) if v > 0 else 0
    return (a + b) / 2 - excess


def affiliation(
    truth: list[Interval],
    predictions: list[Interval],
    bounds: Interval,
) -> tuple[float | None, float | None]:
    """Event affiliation probabilities via exact piecewise-linear integration."""
    if not truth:
        return None, None
    endpoints = [bounds[0], *((a[1] + b[0]) / 2 for a, b in pairwise(truth)), bounds[1]]
    precision, recall = [], []
    for (start, end), (left, right) in zip(truth, pairwise(endpoints), strict=True):
        clipped = [(max(left, a), min(right, b)) for a, b in predictions if a < right and b > left]
        if not clipped:
            recall.append(0.0)
            continue
        width = right - left
        margin = min(start - left, right - end)
        probability, length = 0.0, 0.0
        for a, b in clipped:
            for lo, hi in _pieces(a, b, [start, end, start - margin, end + margin]):
                term = 1.0
                if hi <= start or lo >= end:
                    d0, d1 = max(start - lo, lo - end), max(start - hi, hi - end)
                    term -= (
                        (d0 + d1 + min(d0, margin) + min(d1, margin)) / 2 + end - start
                    ) / width
                probability += (hi - lo) * term
            length += b - a
        precision.append(probability / length)
        breaks = [value for interval in clipped for value in interval]
        breaks.extend((a[1] + b[0]) / 2 for a, b in pairwise(clipped))
        probability = 0.0
        for lo, hi in _pieces(start, end, breaks):
            # The nearest interval is constant over this subinterval.
            mid = (lo + hi) / 2
            a, b = min(clipped, key=lambda item: max(item[0] - mid, mid - item[1], 0))
            d0, d1 = max(a - lo, lo - b, 0), max(a - hi, hi - b, 0)
            probability += (hi - lo) * (
                1
                - (
                    _min_mean(d0, d1, lo - left, hi - left)
                    + _min_mean(d0, d1, right - lo, right - hi)
                )
                / width
            )
        recall.append(probability / (end - start))
    return sum(precision) / len(precision) if precision else None, sum(recall) / len(recall)


@dataclass(slots=True)
class Projection:
    series: Series
    timeline: Timeline
    regimes: np.ndarray[tuple[int], np.dtype[np.int8]]
    reasons: Counter[str]


def project(
    series: tuple[Series, ...], models: dict[DetectorId, EquipmentModel], layout: Layout
) -> dict[DetectorId, list[Projection]]:
    report: dict[DetectorId, list[Projection]] = {kind: [] for kind in models}
    codes = {name: index for index, name in enumerate(layout.regimes)}
    total = 0
    for trace in series:
        clocks, regimes = array("q"), array("b")
        scores = {kind: array("d") for kind in models}
        reasons: dict[DetectorId, Counter[str]] = {kind: Counter() for kind in models}
        for windows in batched(CausalWindows(layout).read(trace), BATCH):
            total += len(windows)
            if total > MAX_ROWS:
                raise DatasetError("equipment evaluation row limit exceeded")
            clocks.extend(item.row.clock for item in windows)
            regimes.extend(codes.get(item.row.regime, -1) for item in windows)
            for kind, model in models.items():
                for result in model.block(windows):
                    scores[kind].append(result.score if result.score is not None else float("nan"))
                    if result.reason is not None:
                        reasons[kind][result.reason] += 1
        axis = np.frombuffer(clocks, dtype=np.int64)
        if (np.diff(axis) < 0).any():
            raise DatasetError("evaluation requires ordered clocks within each trace")
        regime_codes = np.frombuffer(regimes, dtype=np.int8)
        for kind in models:
            timeline = Timeline(
                axis,
                np.frombuffer(scores[kind], dtype=np.float64),
                layout.cadence,
                layout.gap,
                SECOND,
            )
            report[kind].append(Projection(trace, timeline, regime_codes, reasons[kind]))
    return report


def _event_matches(
    predictions: list[Incident],
    truth: tuple[Event, ...],
    timeline: Timeline,
) -> tuple[list[dict[str, JsonValue]], int]:
    matches: list[dict[str, JsonValue]] = []
    used = set()
    for event in truth:
        candidates = [
            i
            for i, alarm in enumerate(predictions)
            if i not in used and event.start <= alarm.start < event.end
        ]
        time = None
        if candidates:
            chosen = candidates[0]
            used.add(chosen)
            time = (predictions[chosen].start - event.start) / SECOND
        span = (timeline.clocks >= event.start) & (timeline.clocks < event.end)
        preexisting: list[JsonValue] = [
            (alarm.start - event.start) / SECOND
            for alarm in predictions
            if alarm.start < event.start <= alarm.end
        ]
        matches.append(
            {
                "event": event.label,
                "delay_seconds": time,
                "preexisting_signed_seconds": preexisting,
                "observed_rows": int(span.sum()),
                "scored_rows": int((span & np.isfinite(timeline.scores)).sum()),
            }
        )
    return matches, len(used)


def _full_metrics(
    timeline: Timeline,
    truth: tuple[Event, ...],
    alarms: list[Incident],
    buffer: int,
) -> dict[str, JsonValue]:
    clocks, scores = timeline.clocks, timeline.scores
    labels = np.zeros(len(clocks), dtype=np.float64)
    for event in truth:
        labels[(clocks >= event.start) & (clocks < event.end)] = 1.0
    finite = np.isfinite(scores)
    classes = set(labels[finite]) == {0.0, 1.0}
    result: dict[str, JsonValue] = {
        "scored_average_precision": float(average_precision_score(labels[finite], scores[finite]))
        if classes
        else None,
        "full_vus_pr": None,
        "affiliation_precision": None,
        "affiliation_recall": None,
    }
    if not 2 <= len(clocks) <= 20_000 or not (np.diff(clocks) == timeline.cadence).all():
        result["full_vus_pr_reason"] = "trace is irregular or exceeds the metric bound"
        result["affiliation_reason"] = "trace is irregular or exceeds the metric bound"
    elif set(labels) != {0.0, 1.0}:
        result["full_vus_pr_reason"] = "requires both truth classes"
        result["affiliation_reason"] = "requires a labeled event and observed non-event exposure"
    else:
        result["full_vus_pr"] = range_pr_vus(labels, np.where(finite, scores, -1.0), buffer)
        origin, last = int(clocks[0]), int(clocks[-1]) + timeline.cadence
        metric_ranges = [
            ((max(event.start, origin) - origin) / SECOND, (min(event.end, last) - origin) / SECOND)
            for event in truth
            if event.start < last and event.end > origin
        ]
        prediction_ranges = [
            (
                (alarm.start - origin) / SECOND,
                (min(alarm.end + timeline.cadence, last) - origin) / SECOND,
            )
            for alarm in alarms
        ]
        # Adjacent records may touch at a scoring discontinuity; they do not overlap.
        precision, recall = affiliation(
            metric_ranges, prediction_ranges, (0.0, (last - origin) / SECOND)
        )
        result.update(affiliation_precision=precision, affiliation_recall=recall)
    return result


def evaluate(
    projections: list[Projection],
    threshold: float | None,
    policy: AlarmPolicy,
    layout: Layout,
    conditional: bool,
    buffer: int,
) -> dict[str, JsonValue]:
    traces: list[JsonValue] = []
    counts: dict[str, Counter[str]] = {name: Counter() for name in (*layout.regimes, "unknown")}
    reasons: Counter[str] = Counter()
    exposure = 0.0
    count = detections = events = outside = 0
    delays: list[float] = []
    for item in projections:
        timeline = item.timeline
        days = timeline.exposure()
        alarms = incidents(timeline, threshold, policy)
        valid = np.isfinite(timeline.scores)
        for index, name in enumerate(layout.regimes):
            mask = item.regimes == index
            counts[name].update(rows=int(mask.sum()), scored=int((mask & valid).sum()))
        counts["unknown"]["rows"] += int((item.regimes < 0).sum())
        for alarm in alarms:
            code = item.regimes[np.searchsorted(timeline.clocks, alarm.start)]
            regime = layout.regimes[code] if code >= 0 else "unknown"
            counts[regime]["alarms"] += 1
        reasons.update(item.reasons)
        exposure += days
        count += len(alarms)
        info: dict[str, JsonValue] = {
            "trace": item.series.identity,
            "rows": len(valid),
            "scored": int(valid.sum()),
            "incidents": records(alarms),
            "observed_days": days,
        }
        if item.series.events is not None:
            matches, matched = _event_matches(alarms, item.series.events, timeline)
            events += len(matches)
            detections += matched
            outside += sum(
                not any(event.start <= alarm.start < event.end for event in item.series.events)
                for alarm in alarms
            )
            for match in matches:
                delay = match["delay_seconds"]
                if isinstance(delay, float):
                    delays.append(delay)
            matches_json: list[JsonValue] = list(matches)
            info.update(events=matches_json, detected=matched)
            if not conditional:
                info.update(_full_metrics(timeline, item.series.events, alarms, buffer))
        traces.append(info)
    rows = sum(tally["rows"] for tally in counts.values())
    scored = sum(tally["scored"] for tally in counts.values())
    labeled = bool(projections) and all(item.series.events is not None for item in projections)
    result: dict[str, JsonValue] = {
        "rows": rows,
        "scored": scored,
        "score_coverage": scored / rows if rows else None,
        "exclusions": dict(reasons),
        "regimes": {name: dict(tally) for name, tally in counts.items()},
        "observed_days": exposure,
        "incident_count": count,
        "incidents_per_observed_day": count / exposure if exposure else None,
        "known_false_alarms_per_observed_day": outside / exposure
        if labeled and not conditional and exposure
        else None,
        "unverified_alarms_per_observed_day": outside / exposure
        if conditional and exposure
        else None,
        "truth": "conditional_source_clock"
        if conditional
        else "labeled"
        if labeled
        else "unlabeled",
        "events": events if labeled else None,
        "confirmations": detections if labeled else None,
        "event_recall": detections / events if events else None,
        "event_precision": detections / count if labeled and not conditional and count else None,
        "median_confirmation_delay_seconds": median(delays) if delays else None,
        "traces": traces,
    }
    for metric in (
        "full_vus_pr",
        "affiliation_precision",
        "affiliation_recall",
        "scored_average_precision",
    ):
        values = [
            float(value)
            for trace in traces
            if isinstance(trace, dict) and isinstance(value := trace.get(metric), (float, int))
        ]
        result[metric] = sum(values) / len(values) if values else None
        result[metric + "_traces"] = len(values)
    return result


def validation_curve(
    projections: list[Projection],
    candidates: JsonValue,
    policy: AlarmPolicy,
) -> list[JsonValue]:
    if not isinstance(candidates, list):
        return []
    result: list[JsonValue] = []
    for record in candidates:
        assert isinstance(record, dict) and isinstance(record["threshold"], float)
        if any(item.series.events is None for item in projections):
            matches = total = None
        else:
            matches = total = 0
            for item in projections:
                assert item.series.events is not None
                alarms = incidents(item.timeline, record["threshold"], policy)
                events, matched = _event_matches(alarms, item.series.events, item.timeline)
                matches += matched
                total += len(events)
        result.append(
            {**record, "event_recall": matches / total if matches is not None and total else None}
        )
    return result


def calibrate_cycles(
    projections: list[Projection], quantiles: tuple[float, ...]
) -> dict[str, JsonValue]:
    values = np.concatenate(
        [p.timeline.scores[np.isfinite(p.timeline.scores)] for p in projections]
    )
    selected = None
    candidates: list[JsonValue] = []
    if len(values):
        for threshold in np.unique(np.quantile(values, quantiles)):
            rate = float(np.mean(values > threshold))
            candidates.append(
                {"threshold": float(threshold), "exceedances_per_100_cycles": 100 * rate}
            )
            if selected is None and rate <= 0.01:
                selected = float(threshold)
    return {
        "threshold": selected,
        "validation_scored_cycles": len(values),
        "budget_exceedances_per_100_cycles": 1,
        "candidates": candidates,
    }


def evaluate_cycles(
    projections: list[Projection],
    threshold: float | None,
    layout: Layout,
) -> dict[str, JsonValue]:
    engines: list[JsonValue] = []
    by_regime: dict[str, JsonValue] = {}
    reasons: Counter[str] = Counter()
    rows = scored = high = 0
    early, later = [0, 0, 0], [0, 0, 0]
    regimes = np.zeros((len(layout.regimes), 3), dtype=np.int64)
    for item in projections:
        values = item.timeline.scores
        valid = np.isfinite(values)
        exceedances = (
            values > threshold if threshold is not None else np.zeros(len(values), dtype=np.bool_)
        )
        rows += len(valid)
        scored += int(valid.sum())
        high += int(exceedances.sum())
        reasons.update(item.reasons)
        first = item.timeline.clocks <= 40 * SECOND
        for mask, period in ((first, early), (~first, later)):
            period[0] += int(mask.sum())
            period[1] += int((mask & valid).sum())
            period[2] += int((mask & exceedances).sum())
        for index in range(len(layout.regimes)):
            mask = item.regimes == index
            regimes[index] += (mask.sum(), (mask & valid).sum(), (mask & exceedances).sum())
        hits = item.timeline.clocks[exceedances]
        engines.append(
            {
                "engine": item.series.identity,
                "cycles": len(values),
                "scored_cycles": int(valid.sum()),
                "exceedances": int(exceedances.sum()) if threshold is not None else None,
                "first_exceedance_cycle": int(hits[0]) // SECOND if len(hits) else None,
                "median_score": float(np.median(values[valid])) if valid.any() else None,
            }
        )
    for name, (n, ok, above) in zip(layout.regimes, regimes, strict=True):
        by_regime[name] = {"cycles": int(n), "scored_cycles": int(ok), "exceedances": int(above)}
    return {
        "axis": "engine_cycle",
        "cycles": rows,
        "scored_cycles": scored,
        "score_coverage": scored / rows if rows else None,
        "exclusions": dict(reasons),
        "threshold_exceedances_per_100_scored_cycles": 100 * high / scored
        if scored and threshold is not None
        else None,
        "early_cycles_1_to_40": {"cycles": early[0], "scored": early[1], "exceedances": early[2]},
        "later_cycles": {"cycles": later[0], "scored": later[1], "exceedances": later[2]},
        "regimes": by_regime,
        "engines": engines,
        "event_metrics_unavailable": "no supplied onset truth or elapsed time",
    }
