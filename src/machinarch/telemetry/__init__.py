"""Typed telemetry records and explicit measurement validity."""

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)

ChannelId = Annotated[str, Field(max_length=64, pattern=r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")]


def parse_offset_timestamp(value: str) -> datetime:
    if _TIMESTAMP.fullmatch(value) and not value.endswith("-00:00"):
        return datetime.fromisoformat(value)
    raise ValueError("expected an ISO 8601 timestamp with explicit offset")


class Validity(StrEnum):
    VALID = "valid"
    MISSING = "missing"
    SENSOR_FAULT = "sensor_fault"


class TelemetrySample(BaseModel):
    """One channel measurement, with an aware timestamp normalized to UTC."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    timestamp: AwareDatetime
    channel: ChannelId
    value: Annotated[float, Field(allow_inf_nan=False)] | None
    validity: Validity

    @field_validator("timestamp", mode="before")
    @classmethod
    def validate_timestamp_format(cls, value: object, info: ValidationInfo) -> datetime:
        if isinstance(value, datetime):
            return value
        if info.mode == "json" and isinstance(value, str):
            return parse_offset_timestamp(value)
        raise ValueError("expected an aware datetime or an ISO 8601 timestamp with explicit offset")

    @field_validator("timestamp")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        try:
            return value.astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("timestamp falls outside the supported UTC range") from exc

    @model_validator(mode="after")
    def validate_measurement(self) -> Self:
        if (self.validity == Validity.VALID) != (self.value is not None):
            raise ValueError(
                "valid measurements require a value and unavailable readings require null"
            )
        return self
