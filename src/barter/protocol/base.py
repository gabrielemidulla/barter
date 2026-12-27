"""What every message is made of.

Records, checked strings, and one format for times.
"""

from datetime import UTC, datetime
import re
from typing import Annotated, Any, ClassVar, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    PlainSerializer,
)
from pydantic_core import CoreSchema, core_schema


class Struct(BaseModel):
    """Immutable and strict.

    Unknown fields are errors and values are never converted.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class Text(str):
    """A string that always matches the pattern of its class.

    Each subclass is its own type, so the type checker refuses an agent ID where
    a transaction ID is expected. An invalid value can never be created.
    """

    __slots__ = ()

    pattern: ClassVar[re.Pattern[str]]

    def __new__(cls, value: str) -> Self:
        """Check the value against the pattern.

        Raises:
            ValueError: The value does not match.
        """
        if not cls.pattern.fullmatch(value):
            raise ValueError(f"not a valid {cls.__name__}: {value[:80]!r}")
        return super().__new__(cls, value)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_after_validator_function(
            cls, core_schema.str_schema(strict=True)
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        del schema, handler
        return {"type": "string", "pattern": f"^(?:{cls.pattern.pattern})$"}


def _read_time(value: object) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("a time needs a time zone")
        try:
            return value.astimezone(UTC)
        except OverflowError as error:
            raise ValueError("this time is too early or too late") from error
    if isinstance(value, str):
        try:
            time = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
                tzinfo=UTC
            )
        except ValueError:
            time = None
        if time is not None and write_time(time) == value:
            return time
    raise ValueError("a time must look like 2026-12-26T09:30:00.000000Z")


def write_time(time: datetime) -> str:
    """Write a time in the one format, in UTC with microseconds."""
    return (
        time.astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _read_any_time(value: object) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as error:
            raise ValueError(
                "a time must look like 2026-12-26T09:30:00Z"
            ) from error
    return _read_time(value)


Timestamp = Annotated[
    datetime, BeforeValidator(_read_time), PlainSerializer(write_time)
]

# For what a model writes, such as terms. It can be in any time zone and leave
# out fractions of a second. The deal that everyone signs always has the one
# format above.
AnyTimestamp = Annotated[
    datetime, BeforeValidator(_read_any_time), PlainSerializer(write_time)
]
