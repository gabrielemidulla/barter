"""What is new for each agent, without a table of events.

Every party of a deal has the position of the log entry in which someone else
last changed it. Entries are saved in the order of their positions, so whoever
has read up to one has missed nothing before it. Messages work the same way for
each recipient.
"""

from typing import NamedTuple

from sqlalchemy import Connection, select, update

from transactor.protocol import canonical
from transactor.protocol.ids import AgentId, TransactionId
from transactor.server.storage import tables
from transactor.server.storage.recovery_mode import CURRENT


class Mark(NamedTuple):
    """How far an agent has read.

    Attributes:
        database: A restored database counts from an earlier position, so older
            marks mean nothing in it.
        entry: Position in the log.
        message: Position of a received message.
    """

    database: str
    entry: int
    message: int


def tell(
    connection: Connection,
    transaction: TransactionId,
    entry: int,
    *,
    only: AgentId | None = None,
    but_not: AgentId | None = None,
) -> None:
    """Only whoever holds the end of the log may do this.

    That keeps the entries in order.
    """
    parties = tables.transaction_parties.c
    query = update(tables.transaction_parties).where(
        parties.transaction == transaction
    )
    if only is not None:
        query = query.where(parties.agent == only)
    if but_not is not None:
        query = query.where(parties.agent != but_not)
    connection.execute(query.values(news=entry))


def now(connection: Connection) -> Mark:
    """Everything up to this entry can already be read."""
    row = connection.execute(
        select(tables.log_head.c.position, CURRENT.label("current"))
    ).one()
    return Mark(
        canonical.digest("transactor.database.v1", row.current)[:16],
        row.position,
        0,
    )
