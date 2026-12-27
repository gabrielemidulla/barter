"""The permanent log. Each entry contains the hash of the one before it.

It holds only signatures, states, hashes and opaque IDs. Nothing readable goes
in.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import Connection, insert, select, text, update

from transactor.protocol import canonical
from transactor.protocol.base import Struct, Timestamp
from transactor.protocol.canonical import Digest
from transactor.server.storage import recovery_mode, tables
from transactor.server.storage.recovery_mode import CURRENT, ClosedError, Mode

# The hash that the very first entry points back to.
START = canonical.digest("transactor.log.v1", None)


class Entry(Struct):
    """One entry of the log."""

    position: int
    at: Timestamp
    kind: str
    body: dict[str, JsonValue]
    previous: Digest

    def hash(self) -> Digest:
        """The hash that the next entry points back to."""
        return canonical.digest("transactor.log.v1", self)


@dataclass(frozen=True, slots=True)
class Head:
    """The end of the log.

    Whoever holds it is the only one who can add to it.
    """

    position: int
    hash: Digest


def lock_head(connection: Connection, *, recovering: bool = False) -> Head:
    """Always the last lock to take, because every other writer waits for it.

    Every change passes here, so this also stops them all after the database was
    restored. `recovering` is for the few that an operator or owner makes before
    it opens again.
    """
    row = connection.execute(
        select(tables.log_head, CURRENT.label("current")).with_for_update(
            of=tables.log_head
        )
    ).one()
    mode = recovery_mode.mode_of(row.history, row.current, row.recovering_from)
    if mode is Mode.CHANGED or (mode is Mode.RECOVERING and not recovering):
        raise ClosedError
    return Head(row.position, row.hash)


def append(
    connection: Connection,
    head: Head,
    at: datetime,
    kind: str,
    body: dict[str, JsonValue],
) -> Head:
    """Add an entry after `head`, which the caller has locked.

    Returns:
        The new end of the log.
    """
    entry = Entry(
        position=head.position + 1,
        at=at,
        kind=kind,
        body=body,
        previous=head.hash,
    )
    new = Head(entry.position, entry.hash())
    connection.execute(
        insert(tables.log).values(
            position=new.position,
            entry=canonical.canonical_json(entry).decode(),
            hash=new.hash,
        )
    )
    connection.execute(
        update(tables.log_head).values(position=new.position, hash=new.hash)
    )
    return new


def read(
    connection: Connection, up_to: int, *, after: int = 0
) -> Iterator[Entry]:
    """The entries after `after`, up to and including `up_to`, in order.

    In small parts, because the log can be larger than the memory. Switches off
    the statement timeout for this database transaction.
    """
    connection.execute(text("SET LOCAL statement_timeout = 0"))
    query = (
        select(tables.log.c.entry)
        .where(tables.log.c.position > after, tables.log.c.position <= up_to)
        .order_by(tables.log.c.position)
    )
    for entry in connection.execute(
        query.execution_options(yield_per=1000)
    ).scalars():
        yield Entry.model_validate_json(entry)


def newest(connection: Connection, kind: str | None = None) -> Entry | None:
    """The last entry, or the last one of this kind."""
    query = (
        select(tables.log.c.entry)
        .order_by(tables.log.c.position.desc())
        .limit(1)
    )
    if kind is not None:
        # It may read the whole log.
        connection.execute(text("SET LOCAL statement_timeout = 0"))
        query = query.where(
            tables.log.c.entry.contains(f'"kind":"{kind}"', autoescape=True)
        )
    found = connection.execute(query).scalar_one_or_none()
    return None if found is None else Entry.model_validate_json(found)


def has(connection: Connection, entry: Digest) -> bool:
    """Whether an entry with this hash is in the log."""
    query = select(tables.log.c.position).where(tables.log.c.hash == entry)
    return connection.execute(query).one_or_none() is not None


def verify(connection: Connection) -> Head:
    """Check the chain of hashes over the whole log.

    Returns:
        The end of the log.

    Raises:
        ValueError: An entry was changed, removed or reordered.
    """
    # Read first, so that entries added in the meantime are left for the next
    # check.
    stored = connection.execute(select(tables.log_head)).one()
    head = Head(0, START)
    for entry in read(connection, stored.position):
        if entry.position != head.position + 1 or entry.previous != head.hash:
            raise ValueError(f"the log is broken at entry {entry.position}")
        head = Head(entry.position, entry.hash())
    if Head(stored.position, stored.hash) != head:
        raise ValueError("the end of the log is missing")
    return head
