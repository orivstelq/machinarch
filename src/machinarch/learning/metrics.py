"""Validation calibration and test metrics with explicit eligibility."""

from dataclasses import asdict, dataclass

import numpy as np
from numpy.typing import NDArray
from pydantic import JsonValue
from sklearn.metrics import auc, precision_recall_curve  # type: ignore[import-untyped]

from machinarch.learning.features import Vector
from machinarch.learning.protocol import AlarmPolicy
from machinarch.learning.synthetic import Event
from machinarch.learning.vus_reference import range_pr_vus

Clocks = NDArray[np.int64]


@dataclass(frozen=True)
class Incident:
    start: int
    end: int
    segment: int


@dataclass(frozen=True)
class Timeline:
    clocks: Clocks
    scores: Vector
    cadence: int
    gap_seconds: int
    units_per_second: int = 1

    def segments(self) -> Clocks:
        elapsed = np.diff(self.clocks, prepend=self.clocks[0] if len(self.clocks) else 0)
        valid = np.isfinite(self.scores)
        boundary = (elapsed <= 0) | (elapsed > self.gap_seconds) | ~valid
        boundary[1:] |= ~valid[:-1]
        return np.cumsum(boundary, dtype=np.int64)

    def exposure(self) -> float:
        if len(self.clocks) == 0:
            return 0.0
        elapsed = np.diff(self.clocks, prepend=self.clocks[0] - self.cadence)
        continuous = (elapsed > 0) & (elapsed <= self.gap_seconds)
        valid = np.isfinite(self.scores)
        continuous[1:] &= valid[:-1]
        seconds = np.where(continuous, np.minimum(elapsed, self.cadence), self.cadence)
        return float(seconds[valid].sum() / (86_400 * self.units_per_second))


def _runs(mask: NDArray[np.bool_], segments: Clocks) -> tuple[Clocks, Clocks]:
    positions = np.flatnonzero(mask)
    if not len(positions):
        return positions, positions
    breaks = np.flatnonzero((np.diff(positions) > 1) | (np.diff(segments[positions]) != 0)) + 1
    return positions[np.r_[0, breaks]], positions[np.r_[breaks - 1, len(positions) - 1]]


def incidents(timeline: Timeline, threshold: float | None, policy: AlarmPolicy) -> list[Incident]:
    if threshold is None or not np.isfinite(threshold):
        return []
    clocks, scores = timeline.clocks, timeline.scores
    segments = timeline.segments()
    first, last = _runs(scores > threshold, segments)
    sustained = ((last - first + 1) >= policy.persistence) & (
        (clocks[last] - clocks[first]) >= policy.minimum_seconds * timeline.units_per_second
    )
    first = first[sustained]
    if not len(first):
        return []
    # The start is the first actual confirmation, never the first candidate reading.
    timed = np.searchsorted(
        clocks, clocks[first] + policy.minimum_seconds * timeline.units_per_second
    )
    confirmed = np.maximum(first + policy.persistence - 1, timed)
    _, low_end = _runs(scores >= threshold * policy.hysteresis_ratio, segments)
    kept: list[Incident] = []
    previous_end_index = -1
    for index in confirmed:
        end = int(low_end[np.searchsorted(low_end, index)])
        if end == previous_end_index:
            continue
        previous_end_index = end
        current = Incident(int(clocks[index]), int(clocks[end]), int(segments[index]))
        if kept and current.segment == kept[-1].segment:
            previous = kept[-1]
            if current.start - previous.end <= policy.merge_seconds * timeline.units_per_second:
                kept[-1] = Incident(previous.start, current.end, current.segment)
                continue
            if current.start - previous.end < policy.cooldown_seconds * timeline.units_per_second:
                continue
        kept.append(current)
    return kept


def calibrate(
    timeline: Timeline, policy: AlarmPolicy, quantiles: tuple[float, ...]
) -> dict[str, JsonValue]:
    return calibrate_traces((timeline,), policy, quantiles)


def calibrate_traces(
    timelines: tuple[Timeline, ...], policy: AlarmPolicy, quantiles: tuple[float, ...]
) -> dict[str, JsonValue]:
    observed = sum(timeline.exposure() for timeline in timelines)
    measured: list[JsonValue] = []
    selected = None
    chosen_count = 0
    if observed > 0:
        valid = np.concatenate([item.scores[np.isfinite(item.scores)] for item in timelines])
        for threshold in np.unique(np.quantile(valid, quantiles)):
            value = float(threshold)
            count = sum(len(incidents(timeline, value, policy)) for timeline in timelines)
            rate = count / observed
            measured.append(
                {"threshold": value, "incidents": count, "incidents_per_observed_day": rate}
            )
            if selected is None and rate <= policy.incidents_per_day:
                selected, chosen_count = value, count
    return {
        "threshold": selected,
        "observed_days": observed,
        "validation_incidents": chosen_count,
        "validation_incidents_per_day": chosen_count / observed if observed else None,
        "status": "calibrated" if selected is not None else "disabled_budget_or_coverage",
        "candidates": measured,
    }


def match_events(alarms: list[Incident], events: tuple[Event, ...]) -> dict[str, JsonValue]:
    available = set(range(len(alarms)))
    matched: list[JsonValue] = []
    missed: list[JsonValue] = []
    for event in events:
        item = next(
            (
                index
                for index, incident in enumerate(alarms)
                if index in available and incident.start < event.end and incident.end >= event.start
            ),
            None,
        )
        if item is None:
            missed.append(event.label)
        else:
            available.remove(item)
            matched.append(
                {
                    "event": event.label,
                    "incident": item,
                    "latency_seconds": max(0, alarms[item].start - event.start),
                }
            )
    outside = sum(
        not any(incident.start < event.end and incident.end >= event.start for event in events)
        for incident in alarms
    )
    return {
        "documented_events": len(events),
        "detected_events": len(matched),
        "missed_events": len(missed),
        "event_recall": len(matched) / len(events) if events else None,
        "matches": matched,
        "misses": missed,
        "incidents_outside_intervals": outside,
    }


def reliable_metrics(
    timeline: Timeline,
    alarms: list[Incident],
    events: tuple[Event, ...],
    vus_slice: tuple[int, int],
    vus_buffer: int,
) -> dict[str, JsonValue]:
    eligible = np.isfinite(timeline.scores)
    labels = np.zeros(len(eligible), dtype=np.float64)
    predicted = np.zeros(len(eligible), dtype=np.bool_)
    for event in events:
        labels[(timeline.clocks >= event.start) & (timeline.clocks < event.end)] = 1
    for alarm in alarms:
        predicted[(timeline.clocks >= alarm.start) & (timeline.clocks <= alarm.end)] = True
    labels_valid = labels[eligible]
    predictions_valid = predicted[eligible]
    true_positive = int(np.count_nonzero(labels_valid * predictions_valid))
    positive = int(np.count_nonzero(labels_valid))
    predicted_positive = int(np.count_nonzero(predictions_valid))
    pr_auc = None
    if 0 < positive < len(labels_valid):
        precision, recall, _ = precision_recall_curve(labels_valid, timeline.scores[eligible])
        pr_auc = float(auc(recall, precision))
    begin, end = vus_slice
    mask = (timeline.clocks >= begin) & (timeline.clocks < end)
    clocks = timeline.clocks[mask]
    expected_rows = (end - begin) // timeline.cadence
    vus = None
    if (
        len(clocks) == expected_rows
        and mask.any()
        and eligible[mask].all()
        and int(clocks[0]) == begin
        and (np.diff(clocks) == timeline.cadence).all()
        and set(np.unique(labels[mask])) == {0.0, 1.0}
    ):
        vus = range_pr_vus(labels[mask], timeline.scores[mask], vus_buffer)
    return {
        **match_events(alarms, events),
        "pointwise_precision": true_positive / predicted_positive if predicted_positive else None,
        "pointwise_recall": true_positive / positive if positive else None,
        "pointwise_pr_auc": pr_auc,
        "pointwise_positive_scored_rows": positive,
        "pointwise_positive_unscored_rows": int(np.count_nonzero(labels[~eligible])),
        "vus_pr": None,
        "vus_pr_reason": "full test has unscorable intervals; windows cannot be concatenated",
        "vus_pr_frozen_slice": vus,
        "vus_pr_max_buffer_rows": vus_buffer,
        "vus_pr_slice": [begin, end],
        "vus_pr_slice_reason": None
        if vus is not None
        else "slice does not meet scoring and regularity requirements",
    }


def records(alarms: list[Incident]) -> list[JsonValue]:
    return [asdict(alarm) for alarm in alarms]
