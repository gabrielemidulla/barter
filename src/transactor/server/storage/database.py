"""One connection pool, and one way to run a database transaction."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import timedelta
import threading
from typing import Any, cast

from psycopg import Connection as Driver
from psycopg.errors import DeadlockDetected, Diagnostic, SerializationFailure
from sqlalchemy import Connection, create_engine, make_url, text
from sqlalchemy.exc import DBAPIError
import structlog

_ATTEMPTS = 6
# The last one is for a process that freezes while it holds locks that others
# wait for.
_LIMITS = (
    "-c lock_timeout=10s -c statement_timeout=30s -c"
    " idle_in_transaction_session_timeout=15s "
    # Only `wait_for_copy` waits for the second copy, so that the rest works
    # without it.
    "-c synchronous_commit=local"
)
# Otherwise a server that vanishes, rather than closing its connections, blocks
# us for minutes.
_NOTICE_A_DEAD_SERVER = {
    "connect_timeout": 10,
    "keepalives_idle": 10,
    "keepalives_interval": 5,
    "keepalives_count": 3,
    "tcp_user_timeout": 30_000,
}
_log = structlog.stdlib.get_logger()


class NoCopyError(Exception):
    """The settings demand a second copy of the database, but none waits."""


class Database:
    """The Postgres database, reached through one connection pool.

    Attributes:
        needs_copy: Whether a second copy of the database is demanded.
    """

    def __init__(
        self,
        url: str,
        password: str | None = None,
        *,
        connections: int = 20,
        needs_copy: bool = False,
    ) -> None:
        self.needs_copy = needs_copy
        address = make_url(url)
        self.engine = create_engine(
            address if password is None else address.set(password=password),
            pool_size=connections,
            max_overflow=0,
            pool_pre_ping=True,
            # Otherwise an error message would contain what we tried to save.
            hide_parameters=True,
            connect_args={"options": _LIMITS} | _NOTICE_A_DEAD_SERVER,
        )

    def run[T](self, work: Callable[[Connection], T]) -> T:
        """Everything `work` does is saved together, or not at all.

        Our locks are taken in one fixed order, so deadlocks are rare. When
        Postgres does report one, nothing was saved and the work starts again.
        """
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                with self.engine.begin() as connection:
                    return work(connection)
            except DBAPIError as error:
                again = isinstance(
                    error.orig, DeadlockDetected | SerializationFailure
                )
                if not again or attempt == _ATTEMPTS:
                    raise
                _log.warning("starting again after a conflict", attempt=attempt)
        raise AssertionError("unreachable")

    def wait_for_copy(self) -> None:
        """Return once the second copy of the database has everything so far.

        If the settings do not demand a second copy, that is at once. Otherwise
        it waits without a limit.

        Raises:
            NoCopyError: Postgres does not wait for a second copy, or someone
                told it to stop waiting.
        """
        if not self._wait_for_copy(None):
            raise NoCopyError(
                "someone told Postgres to stop waiting for the second copy"
            )

    def is_copied(self, within: timedelta) -> bool:
        """Like `wait_for_copy`, but give up after a while.

        Returns False instead of raising an error.
        """
        try:
            return self._wait_for_copy(within)
        except (NoCopyError, DBAPIError):
            return False

    def _wait_for_copy(self, at_most: timedelta | None) -> bool:
        """False if Postgres stopped waiting.

        It then reports success, and only adds a warning.
        """
        if not self.needs_copy:
            return True
        warnings: list[Diagnostic] = []
        with self.engine.connect() as connection:
            found = connection.connection.driver_connection
            assert isinstance(found, Driver)  # noqa: S101
            driver = cast("Driver[Any]", found)
            driver.add_notice_handler(warnings.append)
            try:
                with _cancel_after(driver, at_most), connection.begin():
                    names = connection.execute(
                        text("SHOW synchronous_standby_names")
                    ).scalar_one()
                    if not names:
                        raise NoCopyError(
                            "Postgres is not told to wait for a second copy"
                        )
                    connection.execute(
                        text("SET LOCAL synchronous_commit = on")
                    )
                    # Postgres only waits for a transaction that writes
                    # something.
                    connection.execute(
                        text(
                            "SELECT pg_logical_emit_message(true,"
                            " 'transactor', '')"
                        )
                    )
            finally:
                driver.remove_notice_handler(warnings.append)
        return not warnings

    def close(self) -> None:
        """Close all connections of the pool."""
        self.engine.dispose()


@contextmanager
def _cancel_after(
    driver: "Driver[Any]", at_most: timedelta | None
) -> Generator[None]:
    """Cancel what the connection runs if it takes longer than `at_most`.

    `statement_timeout` cannot do this: Postgres turns it off just before it
    commits.
    """
    if at_most is None:
        yield
        return
    timer = threading.Timer(at_most.total_seconds(), driver.cancel_safe)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        # A late cancel must not hit whoever uses this connection next.
        timer.join()
