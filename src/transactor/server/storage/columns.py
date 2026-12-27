"""Column types that return our own types, checked again when read."""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, override

from pydantic import TypeAdapter
from sqlalchemy import DateTime, Dialect, Numeric, String
from sqlalchemy import Text as SqlText
from sqlalchemy.types import TypeDecorator

from transactor.protocol.amounts import Amount
from transactor.protocol.base import Text


class TextOf[T: Text](TypeDecorator[T]):
    """A string column that reads back as one of our text types.

    `kind` is the type, or a function that reads one of several.
    """

    impl = String
    cache_ok = True

    def __init__(self, kind: Callable[[str], T]) -> None:
        # Compared byte by byte, so that Postgres and Python sort in the same
        # order.
        super().__init__(collation="C")
        self.kind = kind

    @override
    def process_bind_param(
        self, value: T | None, dialect: Dialect
    ) -> str | None:
        return None if value is None else str(value)

    @override
    def process_result_value(
        self, value: Any | None, dialect: Dialect
    ) -> T | None:
        return None if value is None else self.kind(value)


class Document[T](TypeDecorator[T]):
    """A whole object as JSON text.

    Kept as text, so what was hashed never changes form.
    """

    impl = SqlText
    cache_ok = True

    def __init__(self, kind: Any) -> None:
        super().__init__()
        self.kind = kind
        self._adapter: TypeAdapter[T] = TypeAdapter(kind)

    @override
    def process_bind_param(
        self, value: T | None, dialect: Dialect
    ) -> str | None:
        return (
            None if value is None else self._adapter.dump_json(value).decode()
        )

    @override
    def process_result_value(
        self, value: Any | None, dialect: Dialect
    ) -> T | None:
        return None if value is None else self._adapter.validate_json(value)


class Exact(TypeDecorator[Amount]):
    """An exact number column that reads back as an `Amount`."""

    impl = Numeric
    cache_ok = True

    @override
    def process_bind_param(
        self, value: Amount | None, dialect: Dialect
    ) -> Decimal | None:
        return None if value is None else value.value

    @override
    def process_result_value(
        self, value: Any | None, dialect: Dialect
    ) -> Amount | None:
        return None if value is None else Amount(value)


class Moment(TypeDecorator[datetime]):
    """A point in time, always read back in UTC."""

    impl = DateTime(timezone=True)
    cache_ok = True

    @override
    def process_result_value(
        self, value: Any | None, dialect: Dialect
    ) -> datetime | None:
        return None if value is None else value.astimezone(UTC)
