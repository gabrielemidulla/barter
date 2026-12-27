"""Exact amounts.

Floating-point numbers never appear, because rounding would change a hash.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow
from functools import total_ordering
import re
from typing import Any, Self

from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic_core import CoreSchema, core_schema

from transactor.protocol.base import Struct
from transactor.protocol.ids import AnyAsset, Currency

# Shortest form only: "27", never "27.00", "027", "+27" or "2.7e1".
_CANONICAL = re.compile(r"(0|[1-9][0-9]{0,29})(\.[0-9]{0,17}[1-9])?")

# Large enough for any sum or product of valid amounts. Rounding raises instead
# of happening.
_EXACT = Context(prec=200, traps=[Inexact, InvalidOperation, Overflow])


@total_ordering
@dataclass(frozen=True, slots=True, init=False, eq=False)
class Amount:
    """An exact number that is never negative."""

    value: Decimal

    def __init__(self, value: str | int | Decimal) -> None:
        number = _EXACT.create_decimal(value)
        if not number.is_finite() or number < 0:
            raise ValueError(f"an amount must be zero or more: {value}")
        object.__setattr__(self, "value", number)

    @classmethod
    def parse(cls, text: str) -> Self:
        """Read an amount from a message.

        Raises:
            ValueError: The text is not in the canonical, shortest form.
        """
        if not _CANONICAL.fullmatch(text):
            raise ValueError(
                "write an amount in its shortest form, such as 27.5 for 27.50:"
                f" {text[:80]!r}"
            )
        return cls(text)

    def __str__(self) -> str:
        text = format(self.value, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Amount) and self.value == other.value

    def __hash__(self) -> int:
        return hash(self.value)

    def __lt__(self, other: "Amount") -> bool:
        return self.value < other.value

    def __bool__(self) -> bool:
        return self.value != 0

    def __add__(self, other: "Amount") -> "Amount":
        return Amount(_EXACT.add(self.value, other.value))

    def __sub__(self, other: "Amount") -> "Amount":
        """Raises ValueError if the result would be below zero."""
        return Amount(_EXACT.subtract(self.value, other.value))

    def __mul__(self, other: "Amount") -> "Amount":
        return Amount(_EXACT.multiply(self.value, other.value))

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        def read(value: object) -> Amount:
            if isinstance(value, Amount):
                return Amount.parse(str(value))
            if isinstance(value, str):
                return Amount.parse(value)
            raise ValueError("an amount must be written as a string")

        return core_schema.no_info_plain_validator_function(
            read, serialization=core_schema.to_string_ser_schema()
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        del schema, handler
        return {"type": "string", "pattern": f"^{_CANONICAL.pattern}$"}


ZERO = Amount(0)


class Quantity(Struct):
    """How much of one asset."""

    asset: AnyAsset
    amount: Amount


class Money(Struct):
    """An amount in one currency."""

    amount: Amount
    currency: Currency

    def times(self, quantity: Amount) -> "Money":
        """The price of this many, if this is the price of one."""
        return Money(amount=self.amount * quantity, currency=self.currency)


def add_up(
    parts: Iterable[tuple[AnyAsset, Amount]],
) -> dict[AnyAsset, Amount]:
    """The total of each asset."""
    totals: dict[AnyAsset, Amount] = {}
    for asset, amount in parts:
        totals[asset] = totals.get(asset, ZERO) + amount
    return totals
