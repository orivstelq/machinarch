"""Versioned equipment definitions shared by local import and scoring adapters."""

import json
import re
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from machinarch.telemetry import ChannelId, parse_offset_timestamp
from machinarch.telemetry.acquire import DatasetError, Manifest, registry, regular_file
from machinarch.telemetry.metropt import CHANNELS, EPOCH, Ambiguity, get_zone, localize
from machinarch.telemetry.quality import PhysicalRange

MAX_CHANNELS = 64
MAX_PROFILE_BYTES = 65_536
MICROSECOND = timedelta(microseconds=1)
CIVIL = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?")
Text = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")]
Finite = Annotated[float, Field(allow_inf_nan=False)]


class ClockPolicy(Manifest):
    column: Text
    basis: Literal["offset", "civil", "zoned"]
    timezone: Text | None = None
    ambiguity: Ambiguity = "reject"

    @model_validator(mode="after")
    def check_timezone(self) -> Self:
        if (self.timezone is not None) != (self.basis == "zoned"):
            raise ValueError("a timezone is required only for the zoned clock policy")
        if self.timezone is not None:
            get_zone(self.timezone)
        elif self.ambiguity != "reject":
            raise ValueError("clock ambiguity policy applies only to zoned timestamps")
        return self

    def query_text(self, coordinate: int) -> str | None:
        """Render a query bound only if the profile maps it back to the same instant."""
        try:
            clock = EPOCH + coordinate * MICROSECOND
            if self.timezone is not None:
                clock = (
                    clock.replace(tzinfo=UTC)
                    .astimezone(get_zone(self.timezone))
                    .replace(tzinfo=None)
                )
            text = clock.isoformat(timespec="microseconds")
            if self.basis == "offset":
                text += "Z"
            return text if self.coordinate(text) == coordinate else None
        except (ValueError, OverflowError):
            # A proposed upper bound can land in a rejected or opposite DST fold.
            return None

    def coordinate(self, source: str) -> int:
        try:
            if self.basis == "offset":
                clock = parse_offset_timestamp(source).astimezone(UTC).replace(tzinfo=None)
            else:
                if not CIVIL.fullmatch(source):
                    raise DatasetError("expected an ISO civil timestamp without an offset")
                clock = datetime.fromisoformat(source)
                if self.timezone is not None:
                    clock = localize(clock, get_zone(self.timezone), self.ambiguity).replace(
                        tzinfo=None
                    )
        except OverflowError as exc:
            raise DatasetError("timestamp falls outside the supported clock range") from exc
        return (clock - EPOCH) // MICROSECOND


class Signal(Manifest):
    name: ChannelId
    unit: Text
    subsystem: ChannelId

    @field_validator("unit")
    @classmethod
    def check_unit(cls, unit: str) -> str:
        if unit != unit.strip():
            raise ValueError("provide a nonblank unit without surrounding whitespace")
        return unit


class ChannelSpec(Signal):
    column: Text
    kind: Literal["analog", "digital"]
    physical_range: PhysicalRange | None = None

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.kind == "digital" and self.physical_range is not None:
            raise ValueError("binary digital channels have an implicit 0/1 range")
        return self


class Difference(Signal):
    left: ChannelId
    right: ChannelId


class RegimeBound(Manifest):
    channel: ChannelId
    minimum: Finite | None = None
    maximum: Finite | None = None

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        if self.minimum is None and self.maximum is None:
            raise ValueError("a regime bound needs at least one endpoint")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("regime endpoints must be ordered")
        return self

    def matches(self, value: float | None) -> bool:
        return (
            value is not None
            and (self.minimum is None or self.minimum <= value)
            and (self.maximum is None or value <= self.maximum)
        )


class RegimeRule(Manifest):
    name: ChannelId
    bounds: Annotated[tuple[RegimeBound, ...], Field(min_length=1, max_length=MAX_CHANNELS)]


class EquipmentProfile(Manifest):
    schema_version: Literal[1]
    equipment_id: ChannelId
    display_name: Text
    clock: ClockPolicy
    cadence_s: Annotated[float, Field(ge=0.000001, le=86_400)]
    gap_factor: Annotated[float, Field(gt=1, le=100)]
    missing_policy: Literal["flag", "reject"] = "flag"
    gap_policy: Literal["flag", "reject"] = "flag"
    flatline_after: Annotated[int, Field(ge=2, le=100_000)] = 60
    channels: Annotated[tuple[ChannelSpec, ...], Field(min_length=1, max_length=MAX_CHANNELS)]
    derived: Annotated[tuple[Difference, ...], Field(max_length=MAX_CHANNELS)] = ()
    regimes: Annotated[tuple[RegimeRule, ...], Field(max_length=16)] = ()
    model_inputs: Annotated[tuple[ChannelId, ...], Field(min_length=1, max_length=MAX_CHANNELS)]

    @model_validator(mode="after")
    def check_references(self) -> Self:
        columns = [self.clock.column, *(channel.column for channel in self.channels)]
        if len({column.lower() for column in columns}) != len(columns):
            raise ValueError("source columns must be unique, ignoring case")
        analog_units = {item.name: item.unit for item in self.channels if item.kind == "analog"}
        names = {item.name for item in self.signals}
        if len(names) != len(self.signals) or len(names) > MAX_CHANNELS:
            raise ValueError("signal IDs must be unique and the total must be at most 64")
        for item in self.derived:
            if (
                item.left == item.right
                or analog_units.get(item.left) != item.unit
                or analog_units.get(item.right) != item.unit
            ):
                raise ValueError("a difference requires two distinct analog inputs in its unit")
        if not set(self.model_inputs) <= names or len(set(self.model_inputs)) != len(
            self.model_inputs
        ):
            raise ValueError("model inputs must name distinct registered signals")
        regimes = {rule.name for rule in self.regimes}
        if len(regimes) != len(self.regimes) or regimes & {"unknown", "transition"}:
            raise ValueError("regime names must be distinct and cannot use reserved states")
        for rule in self.regimes:
            refs = {bound.channel for bound in rule.bounds}
            if not refs <= names or len(refs) != len(rule.bounds):
                raise ValueError("a regime rule must reference distinct registered signals")
        return self

    @property
    def signals(self) -> tuple[ChannelSpec | Difference, ...]:
        return (*self.channels, *self.derived)

    @property
    def gap_limit_us(self) -> int:
        """Largest continuous integer delta, using the original import boundary."""
        return int(self.cadence_s * 1_000_000 * self.gap_factor)

    def regime(self, values: dict[str, float | None]) -> str:
        if not self.regimes:
            return "normal"
        matches = [
            rule.name
            for rule in self.regimes
            if all(bound.matches(values[bound.channel]) for bound in rule.bounds)
        ]
        return matches[0] if len(matches) == 1 else "unknown"


def unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key!r}")
        result[key] = value
    return result


def check_json_keys(blob: bytes) -> None:
    try:
        json.loads(blob.decode("utf-8"), object_pairs_hook=unique_keys)
    except RecursionError as exc:
        raise DatasetError("JSON is nested too deeply") from exc


def read_profile(path: Path) -> EquipmentProfile:
    with regular_file(registry(path)).open("rb") as stream:
        blob = stream.read(MAX_PROFILE_BYTES + 1)
    if len(blob) > MAX_PROFILE_BYTES:
        raise DatasetError("profile exceeds 64 KiB")
    check_json_keys(blob)
    return EquipmentProfile.model_validate_json(blob)


class Preset(StrEnum):
    METROPT3 = "metropt3"
    SYNTHETIC = "synthetic"


def preset_profile(preset: Preset) -> EquipmentProfile:
    metropt = preset is Preset.METROPT3
    model_inputs = tuple(item.name for item in CHANNELS[:9])
    return EquipmentProfile(
        schema_version=1,
        equipment_id="metropt3.train_apu" if metropt else "synthetic.compressor",
        display_name="MetroPT-3 air production unit" if metropt else "Synthetic compressor",
        clock=ClockPolicy(column="timestamp", basis="civil" if metropt else "offset"),
        cadence_s=10,
        gap_factor=1.5,
        channels=tuple(
            ChannelSpec(
                name=item.name,
                unit=item.unit,
                kind=item.kind,
                column=item.source if metropt else item.name,
                subsystem="pneumatic"
                if index < 5
                else {5: "thermal", 6: "electrical"}.get(index, "valves"),
            )
            for index, item in enumerate(CHANNELS if metropt else CHANNELS[:9])
        ),
        regimes=tuple(
            RegimeRule(
                name=name,
                bounds=(
                    RegimeBound(channel="comp", minimum=comp, maximum=comp),
                    RegimeBound(channel="dv_electric", minimum=outlet, maximum=outlet),
                ),
            )
            for name, comp, outlet in (("loaded", 0, 1), ("off_or_offloaded", 1, 0))
        ),
        model_inputs=model_inputs,
    )
