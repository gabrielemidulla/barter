"""One connection pool, and one way to run a database transaction."""

from collections.abc import Callable

import structlog
from psycopg.errors import DeadlockDetected, SerializationFailure
from sqlalchemy import Connection, create_engine, make_url
from sqlalchemy.exc import DBAPIError

_ATTEMPTS = 6
_log = structlog.stdlib.get_logger()


class Database:
    def __init__(self, url: str, password: str | None = None, *, connections: int = 20) -> None:
        address = make_url(url)
        self.engine = create_engine(
            address if password is None else address.set(password=password),
            pool_size=connections,
            max_overflow=0,
            pool_pre_ping=True,
            connect_args={"options": "-c lock_timeout=10s -c statement_timeout=30s"},
        )

    def run[T](self, work: Callable[[Connection], T]) -> T:
        """Everything `work` does is saved together, or not at all.

        Our locks are taken in one fixed order, so deadlocks are rare. When Postgres does
        report one, nothing was saved and the work starts again.
        """
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                with self.engine.begin() as connection:
                    return work(connection)
            except DBAPIError as error:
                again = isinstance(error.orig, DeadlockDetected | SerializationFailure)
                if not again or attempt == _ATTEMPTS:
                    raise
                _log.warning("starting again after a conflict", attempt=attempt)
        raise AssertionError("unreachable")

    def close(self) -> None:
        self.engine.dispose()
