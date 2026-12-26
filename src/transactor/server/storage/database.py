"""One connection pool, and one way to run a database transaction."""

from collections.abc import Callable

import structlog
from psycopg.errors import DeadlockDetected, SerializationFailure
from sqlalchemy import Connection, create_engine, make_url, text
from sqlalchemy.exc import DBAPIError

_ATTEMPTS = 6
# The last one is for a process that freezes while it holds locks that others wait for.
_LIMITS = "-c lock_timeout=10s -c statement_timeout=30s -c idle_in_transaction_session_timeout=15s"
# Otherwise a server that vanishes, rather than closing its connections, blocks us for minutes.
_NOTICE_A_DEAD_SERVER = {
    "connect_timeout": 10,
    "keepalives_idle": 10,
    "keepalives_interval": 5,
    "keepalives_count": 3,
    "tcp_user_timeout": 30_000,
}
_log = structlog.stdlib.get_logger()


class Database:
    def __init__(self, url: str, password: str | None = None, *, connections: int = 20) -> None:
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

    def wait_for_copy(self) -> None:
        """Returns once everything saved so far is also in the second copy of the database.

        Without a second copy, that is at once. There must be no time limit here: Postgres
        would then stop waiting and still report success.
        """
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL synchronous_commit = on"))
            connection.execute(text("SET LOCAL statement_timeout = 0"))
            # Postgres only waits for a transaction that writes something.
            connection.execute(text("SELECT pg_logical_emit_message(true, 'transactor', '')"))

    def close(self) -> None:
        self.engine.dispose()
