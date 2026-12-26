"""Base class for every message, and the one format for times."""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, PlainSerializer


class Struct(BaseModel):
    """Immutable, and strict: unknown fields are errors and values are never converted."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


def _read_time(value: object) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("a time needs a time zone")
        return value.astimezone(UTC)
    if isinstance(value, str):
        try:
            time = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
        except ValueError:
            time = None
        if time is not None and write_time(time) == value:
            return time
    raise ValueError("a time must look like 2026-12-26T09:30:00.000000Z")


def write_time(time: datetime) -> str:
    return time.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


Timestamp = Annotated[datetime, BeforeValidator(_read_time), PlainSerializer(write_time)]
