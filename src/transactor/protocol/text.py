"""Base class for strings that are checked once and then trusted."""

import re
from typing import Any, ClassVar, Self

from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic_core import CoreSchema, core_schema


class Text(str):
    """A string that always matches the pattern of its class.

    Each subclass is its own type, so the type checker refuses an agent ID where a
    transaction ID is expected. An invalid value can never be created.
    """

    __slots__ = ()

    pattern: ClassVar[re.Pattern[str]]

    def __new__(cls, value: str) -> Self:
        if not cls.pattern.fullmatch(value):
            raise ValueError(f"not a valid {cls.__name__}: {value[:80]!r}")
        return super().__new__(cls, value)

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        return core_schema.no_info_after_validator_function(
            cls, core_schema.str_schema(strict=True)
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        del schema, handler
        return {"type": "string", "pattern": f"^(?:{cls.pattern.pattern})$"}
