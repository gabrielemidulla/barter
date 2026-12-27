"""Which worker is busy with which deal.

A worker takes a job for a limited time, under a number that goes up whenever
the job changes hands. Everything it saves checks that number first.
"""

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime

from psycopg import Connection as Driver
from sqlalchemy import Connection, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as upsert

from transactor.protocol.ids import ServiceName, TransactionId
from transactor.server.storage import tables
from transactor.server.storage.database import Database


@dataclass(frozen=True, slots=True)
class Job:
    """One thing for a worker to do for one deal.

    Attributes:
        number: Goes up whenever the job changes hands.
        service: The outside service that the next step needs.
    """

    transaction: TransactionId
    number: int
    service: ServiceName


def add(
    connection: Connection,
    transaction: TransactionId,
    service: ServiceName,
    now: datetime,
) -> None:
    """There is something to do now, for whichever worker is first."""
    connection.execute(
        upsert(tables.jobs)
        .values(
            transaction=transaction,
            service=service,
            due_at=now,
            waiting_since=now,
        )
        .on_conflict_do_update(
            index_elements=[tables.jobs.c.transaction],
            set_={
                "service": service,
                "due_at": now,
                "waiting_since": now,
                "number": tables.jobs.c.number + 1,
            },
        )
    )
    connection.execute(text("SELECT pg_notify('jobs', '')"))


def pause(connection: Connection, transaction: TransactionId) -> None:
    """Nothing to do until an operator decides.

    The number is kept, so it never repeats.
    """
    connection.execute(
        update(tables.jobs)
        .where(tables.jobs.c.transaction == transaction)
        .values(due_at=None)
    )


def remove(connection: Connection, transaction: TransactionId) -> None:
    """Delete the job of a deal that needs no more work."""
    connection.execute(
        delete(tables.jobs).where(tables.jobs.c.transaction == transaction)
    )


def take(
    connection: Connection,
    now: datetime,
    until: datetime,
    *,
    but_not: Collection[ServiceName] = (),
) -> Job | None:
    """The job that has waited longest, or None.

    It is ours until the given time.
    """
    found = connection.execute(
        select(
            tables.jobs.c.transaction,
            tables.jobs.c.number,
            tables.jobs.c.service,
        )
        .where(
            tables.jobs.c.due_at <= now, tables.jobs.c.service.not_in(but_not)
        )
        .order_by(tables.jobs.c.due_at, tables.jobs.c.transaction)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).one_or_none()
    if found is None:
        return None
    job = Job(found.transaction, found.number + 1, found.service)
    connection.execute(
        update(tables.jobs)
        .where(tables.jobs.c.transaction == job.transaction)
        .values(number=job.number, due_at=until)
    )
    return job


def keep(connection: Connection, job: Job, until: datetime) -> bool:
    """Hold a job for longer, or put it off.

    False if another worker has taken over.
    """
    done = connection.execute(
        update(tables.jobs)
        .where(
            tables.jobs.c.transaction == job.transaction,
            tables.jobs.c.number == job.number,
        )
        .values(due_at=until)
    )
    return done.rowcount == 1


def ask_later(connection: Connection, job: Job, at: datetime) -> None:
    """The service has answered, but it is not done yet.

    Until then nothing is late.
    """
    connection.execute(
        update(tables.jobs)
        .where(
            tables.jobs.c.transaction == job.transaction,
            tables.jobs.c.number == job.number,
        )
        .values(due_at=at, waiting_since=at)
    )


def next_due(connection: Connection) -> datetime | None:
    """When there is something to do again.

    None if every job waits for an operator.
    """
    return connection.execute(
        select(func.min(tables.jobs.c.due_at))
    ).scalar_one()


def count_due(
    connection: Connection, now: datetime
) -> tuple[int, datetime | None]:
    """Count the due jobs, and find the one that is stuck the longest.

    Returns:
        How many jobs nobody has taken yet, and since when the oldest of all
        gets nowhere (None if there are no jobs).
    """
    query = select(
        func.count().filter(tables.jobs.c.due_at <= now),
        func.min(tables.jobs.c.waiting_since),
    ).where(tables.jobs.c.due_at.is_not(None))
    count, oldest = connection.execute(query).one()
    return count, oldest


def lock(connection: Connection, job: Job) -> bool:
    """Is it still ours?

    If so, nobody can take it before this database transaction ends.
    """
    found = connection.execute(
        select(tables.jobs.c.transaction)
        .where(
            tables.jobs.c.transaction == job.transaction,
            tables.jobs.c.number == job.number,
        )
        .with_for_update()
    )
    return found.one_or_none() is not None


def listen(
    database: Database, wake: Callable[[], None], keep_going: Callable[[], bool]
) -> None:
    """Call `wake` whenever a job is added. Checks `keep_going` every second."""
    with database.engine.connect() as connection:
        connection.execution_options(isolation_level="AUTOCOMMIT")
        connection.execute(text("LISTEN jobs"))
        driver = connection.connection.driver_connection
        assert isinstance(driver, Driver)  # noqa: S101
        try:
            while keep_going():
                for _ in driver.notifies(timeout=1, stop_after=1):
                    wake()
        finally:
            # Nobody else should get a connection that is still listening.
            connection.invalidate()
