"""What happens while the second copy of the database is missing."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import time

import pytest
from sqlalchemy import Connection, text
from testcontainers.community.postgres import PostgresContainer

from transactor.server.storage.database import Database, NoCopyError


@pytest.fixture
def lonely() -> Iterator[Database]:
    """A Postgres that waits for a second copy, which never appears."""
    container = PostgresContainer(
        "postgres:18-alpine", driver="psycopg"
    ).with_command(
        "postgres -c synchronous_standby_names=copy -c synchronous_commit=local"
    )
    with container as running:
        database = Database(
            running.get_connection_url(), connections=3, needs_copy=True
        )
        yield database
        database.close()


def test_waiting_for_a_missing_copy_ends(lonely: Database) -> None:
    started = time.monotonic()
    for _ in range(3):  # The connection stays usable.
        assert not lonely.is_copied(timedelta(seconds=0.5))
    assert 1.5 <= time.monotonic() - started < 10


def test_going_on_without_a_copy_does_not_wait(lonely: Database) -> None:
    lonely.needs_copy = (
        False  # The operator said so. Postgres itself still waits for one.
    )
    started = time.monotonic()
    lonely.wait_for_copy()
    assert lonely.is_copied(timedelta(seconds=0.5))
    assert time.monotonic() - started < 1


def test_a_wait_that_someone_ends_does_not_count(lonely: Database) -> None:
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(lonely.wait_for_copy)
        while lonely.run(_stop_waiting) == 0:
            time.sleep(0.05)
        with pytest.raises(NoCopyError):
            waiting.result(10)


def _stop_waiting(connection: Connection) -> int:
    query = (
        "SELECT pg_cancel_backend(pid) FROM pg_stat_activity WHERE wait_event ="
        " 'SyncRep'"
    )
    return len(connection.execute(text(query)).all())
