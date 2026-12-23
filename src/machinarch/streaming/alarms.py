"""Incremental form of the frozen incident policy on chronological telemetry."""

from dataclasses import dataclass, replace
from math import isfinite
from typing import Literal

from machinarch.learning.protocol import AlarmPolicy

IncidentPhase = Literal["confirmed", "closing", "finalized"]
AlarmState = Literal["normal", "candidate", "confirmed", "closing", "finalized", "unscorable"]


@dataclass(frozen=True, slots=True)
class Alarm:
    id: int
    state: IncidentPhase
    start: int
    end: int
    segment: int
    first_row: int
    last_row: int


class IncidentMachine:
    def __init__(
        self,
        threshold: float | None,
        policy: AlarmPolicy,
        gap_seconds: int,
        units_per_second: int = 1,
    ) -> None:
        self.threshold, self.policy, self.gap_seconds = threshold, policy, gap_seconds
        self.units_per_second = units_per_second
        self.segment = self.count = self.high = 0
        self.first_high = 0
        self.last_clock: int | None = None
        self.last_valid = False
        self.low_handled = False
        self.pending: Alarm | None = None
        self.previous_end: int | None = None
        self.state: AlarmState = "normal"

    def finish(self) -> tuple[Alarm, ...]:
        if self.pending is None:
            return ()
        final = replace(self.pending, state="finalized")
        self.pending = None
        self.previous_end = final.end
        self.state = "finalized"
        return (final,)

    def update(self, clock: int, row: int, score: float | None) -> tuple[Alarm, ...]:
        valid = score is not None and isfinite(score)
        boundary = (
            self.last_clock is None
            or not 0 < clock - self.last_clock <= self.gap_seconds
            or not valid
            or not self.last_valid
        )
        self.last_clock, self.last_valid = clock, valid
        updates: list[Alarm] = []
        if boundary:
            updates.extend(self.finish())
            self.segment += 1
            self.previous_end = None
            self.high = 0
            self.low_handled = False
        if score is None or not valid:
            self.state = "unscorable"
            return tuple(updates)
        threshold = self.threshold
        if threshold is None:
            self.state = "normal"
            return tuple(updates)

        if (
            self.pending is not None
            and self.pending.state == "closing"
            and clock - self.pending.end > self.policy.merge_seconds * self.units_per_second
        ):
            updates.extend(self.finish())

        above_low = score >= threshold * self.policy.hysteresis_ratio
        if not above_low:
            self.low_handled = False
            if self.pending is not None and self.pending.state == "confirmed":
                self.pending = replace(self.pending, state="closing")
                updates.append(self.pending)
                if clock - self.pending.end > self.policy.merge_seconds * self.units_per_second:
                    updates.extend(self.finish())
        elif self.pending is not None and self.pending.state == "confirmed":
            self.pending = replace(self.pending, end=clock, last_row=row)

        if score > threshold:
            if not self.high:
                self.first_high = clock
            self.high += 1
        else:
            self.high = 0

        if (
            not self.low_handled
            and self.high >= self.policy.persistence
            and clock - self.first_high >= self.policy.minimum_seconds * self.units_per_second
        ):
            self.low_handled = True
            if self.pending is not None:
                self.pending = replace(self.pending, state="confirmed", end=clock, last_row=row)
                updates.append(self.pending)
            elif (
                self.previous_end is None
                or clock - self.previous_end >= self.policy.cooldown_seconds * self.units_per_second
            ):
                self.count += 1
                self.pending = Alarm(self.count, "confirmed", clock, clock, self.segment, row, row)
                updates.append(self.pending)

        if self.pending is not None:
            self.state = self.pending.state
        elif self.high and not self.low_handled:
            self.state = "candidate"
        elif updates and updates[-1].state == "finalized":
            self.state = "finalized"
        else:
            self.state = "normal"
        return tuple(updates)
