"""Deletes what a deal said, or who someone is. The log and the balances stay."""

from datetime import datetime

from sqlalchemy import Connection, String, cast, delete, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as upsert

from transactor.protocol.amounts import ZERO
from transactor.protocol.ids import AgentId, PrincipalId, TransactionId
from transactor.server.storage import messages, requests
from transactor.server.storage.tables import (
    agents,
    approvals,
    balances,
    commitments,
    contents,
    erasures,
    handed_in,
    joins,
    keys,
    logins,
    mandates,
    movements,
    transaction_parties,
    transactions,
)

_ERASED = "erased"
_ENDED = ("committed", "cancelled", "rolled-back")


def erase_content(connection: Connection, transaction: TransactionId, now: datetime) -> None:
    """Also for a deal that is not known here, so that it cannot come back."""
    remember(connection, transaction, now)
    connection.execute(delete(contents).where(contents.c.transaction == transaction))
    connection.execute(delete(movements).where(movements.c.transaction == transaction))
    connection.execute(delete(handed_in).where(handed_in.c.transaction == transaction))
    messages.delete_about(connection, transaction)
    requests.forget_body(connection, transaction)
    put_off(connection, transaction, None)


def forget_amounts(connection: Connection, before: datetime) -> None:
    """What erased deals cost. It counts towards the limits of a mandate until its period ends."""
    connection.execute(
        delete(commitments).where(
            commitments.c.signed_at < before,
            commitments.c.transaction.in_(select(erasures.c.transaction)),
        )
    )


def remember(connection: Connection, transaction: TransactionId, now: datetime) -> None:
    """Note that this deal has to be erased, now or as soon as it has ended."""
    connection.execute(
        upsert(erasures).values(transaction=transaction, at=now).on_conflict_do_nothing()
    )


def not_done(connection: Connection) -> list[TransactionId]:
    """Deals that must be erased but still have their content. Only after a restore."""
    query = select(erasures.c.transaction).join(
        contents, contents.c.transaction == erasures.c.transaction
    )
    return list(connection.execute(query).scalars())


def is_erased(connection: Connection, transaction: TransactionId) -> bool:
    found = select(erasures.c.at).where(erasures.c.transaction == transaction)
    return connection.execute(found).one_or_none() is not None


def was_party(connection: Connection, transaction: TransactionId, agent: AgentId) -> bool:
    """Whether this deal was erased and the agent signed it or could have."""
    return (
        connection.execute(
            select(erasures.c.at)
            .join(transaction_parties, transaction_parties.c.transaction == erasures.c.transaction)
            .where(erasures.c.transaction == transaction, transaction_parties.c.agent == agent)
        ).one_or_none()
        is not None
    )


def due(connection: Connection, before: datetime) -> list[TransactionId]:
    """Deals with personal data that nobody can refund any more since then."""
    query = (
        select(transactions.c.id)
        .where(transactions.c.erase_from <= before)
        .order_by(transactions.c.erase_from)
    )
    return list(connection.execute(query).scalars())


def put_off(connection: Connection, transaction: TransactionId, until: datetime | None) -> None:
    connection.execute(
        update(transactions).where(transactions.c.id == transaction).values(erase_from=until)
    )


def holds_units(connection: Connection, transaction: TransactionId) -> bool:
    """Whether something is still in this deal's escrow."""
    query = select(balances.c.total).where(
        balances.c.owner == str(transaction), balances.c.total > ZERO
    )
    return connection.execute(query.limit(1)).one_or_none() is not None


def is_needed(connection: Connection, principal: PrincipalId) -> bool:
    """Whether a deal that its agents signed still runs, or still has units in escrow.

    Offers that they did not sign do not count, or a stranger could prevent an erasure.
    """
    in_escrow = select(balances.c.owner).where(
        balances.c.owner == cast(transactions.c.id, String), balances.c.total > ZERO
    )
    query = (
        select(transactions.c.id)
        .join(transaction_parties, transaction_parties.c.transaction == transactions.c.id)
        .join(agents, agents.c.id == transaction_parties.c.agent)
        .where(
            agents.c.principal == principal,
            transaction_parties.c.signed,
            or_(transactions.c.state.not_in(_ENDED), in_escrow.exists()),
        )
    )
    return connection.execute(query.limit(1)).first() is not None


def delete_drafts(connection: Connection, before: datetime, limit: int) -> int:
    """Delete drafts that ended unsigned before this time. Nobody but their author saw them."""
    later = transactions.alias()
    found = list(
        connection.execute(
            select(transactions.c.id)
            .where(
                transactions.c.state == "cancelled",
                not_(transactions.c.proposed),
                transactions.c.ended_at < before,
                not_(select(later.c.id).where(later.c.link_to == transactions.c.id).exists()),
            )
            .limit(limit)
        ).scalars()
    )
    for table in (contents, approvals, transaction_parties):
        connection.execute(delete(table).where(table.c.transaction.in_(found)))
    requests.forget(connection, found)
    connection.execute(delete(transactions).where(transactions.c.id.in_(found)))
    return len(found)


def erase_identity(connection: Connection, principal: PrincipalId) -> None:
    """Nobody can then tell who the principal's and agents' IDs belonged to, or act for them."""
    mine = select(agents.c.id).where(agents.c.principal == principal).scalar_subquery()
    subjects = select(logins.c.subject).where(logins.c.principal == principal).scalar_subquery()
    connection.execute(update(keys).where(keys.c.agent.in_(mine)).values(active=False))
    connection.execute(delete(mandates).where(mandates.c.agent.in_(mine)))
    messages.delete_of(connection, principal)
    connection.execute(delete(joins).where(joins.c.login.in_(subjects)))
    connection.execute(
        delete(logins).where(or_(logins.c.principal == principal, logins.c.agent.in_(mine)))
    )
    connection.execute(
        update(agents).where(agents.c.principal == principal).values(name=_ERASED, listed=False)
    )
