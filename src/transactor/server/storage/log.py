"""The permanent log. Each entry contains the hash of the one before it.

It holds only signatures, states, hashes and opaque IDs. Nothing readable goes in.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import Connection, insert, select, text, update

from transactor.protocol.canonical import Digest, canonical_json, digest
from transactor.protocol.struct import Struct, Timestamp
from transactor.server.storage.history import CURRENT, ClosedError, Mode, mode_of
from transactor.server.storage.tables import log, log_head

START = digest("transactor.log.v1", None)
"""The hash that the very first entry points back to."""


class Entry(Struct):
    position: int
    at: Timestamp
    kind: str
    body: dict[str, JsonValue]
    previous: Digest

    def hash(self) -> Digest:
        return digest("transactor.log.v1", self)


@dataclass(frozen=True, slots=True)
class Head:
    """The end of the log. Whoever holds it is the only one who can add to it."""

    position: int
    hash: Digest


def lock_head(connection: Connection, *, recovering: bool = False) -> Head:
    """Always the last lock to take, because every other writer waits for it.

    Every change passes here, so this also stops them all after the database was restored.
    `recovering` is for the few that an operator or owner makes before it opens again.
    """
    row = connection.execute(
        select(log_head, CURRENT.label("current")).with_for_update(of=log_head)
    ).one()
    mode = mode_of(row.history, row.current, row.recovering_from)
    if mode is Mode.CHANGED or (mode is Mode.RECOVERING and not recovering):
        raise ClosedError
    return Head(row.position, row.hash)


def append(
    connection: Connection, head: Head, at: datetime, kind: str, body: dict[str, JsonValue]
) -> Head:
    entry = Entry(position=head.position + 1, at=at, kind=kind, body=body, previous=head.hash)
    new = Head(entry.position, entry.hash())
    connection.execute(
        insert(log).values(
            position=new.position, entry=canonical_json(entry).decode(), hash=new.hash
        )
    )
    connection.execute(update(log_head).values(position=new.position, hash=new.hash))
    return new


def read(connection: Connection, up_to: int, *, after: int = 0) -> Iterator[Entry]:
    """In small parts, because the log can be larger than the memory."""
    connection.execute(text("SET LOCAL statement_timeout = 0"))
    query = (
        select(log.c.entry)
        .where(log.c.position > after, log.c.position <= up_to)
        .order_by(log.c.position)
    )
    for entry in connection.execute(query.execution_options(yield_per=1000)).scalars():
        yield Entry.model_validate_json(entry)


def newest(connection: Connection, kind: str | None = None) -> Entry | None:
    """The last entry, or the last one of this kind."""
    query = select(log.c.entry).order_by(log.c.position.desc()).limit(1)
    if kind is not None:
        connection.execute(text("SET LOCAL statement_timeout = 0"))  # It may read the whole log.
        query = query.where(log.c.entry.contains(f'"kind":"{kind}"', autoescape=True))
    found = connection.execute(query).scalar_one_or_none()
    return None if found is None else Entry.model_validate_json(found)


def has(connection: Connection, entry: Digest) -> bool:
    query = select(log.c.position).where(log.c.hash == entry)
    return connection.execute(query).one_or_none() is not None


def verify(connection: Connection) -> Head:
    """Raises ValueError if an entry was changed, removed or reordered."""
    # Read first, so that entries added in the meantime are left for the next check.
    stored = connection.execute(select(log_head)).one()
    head = Head(0, START)
    for entry in read(connection, stored.position):
        if entry.position != head.position + 1 or entry.previous != head.hash:
            raise ValueError(f"the log is broken at entry {entry.position}")
        head = Head(entry.position, entry.hash())
    if Head(stored.position, stored.hash) != head:
        raise ValueError("the end of the log is missing")
    return head
