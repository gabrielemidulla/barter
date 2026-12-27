"""Deletes what a deal said, or who someone is.

The log and the balances stay.
"""

from datetime import datetime

from sqlalchemy import (
    Connection,
    String,
    cast,
    delete,
    not_,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as upsert

from transactor.protocol.amounts import ZERO
from transactor.protocol.ids import AgentId, PrincipalId, TransactionId
from transactor.server.storage import messages, requests, tables

_ERASED = "erased"
_ENDED = ("committed", "cancelled", "rolled-back")


def erase_content(
    connection: Connection, transaction: TransactionId, now: datetime
) -> None:
    """Also for a deal that is not known here, so that it cannot come back."""
    remember(connection, transaction, now)
    connection.execute(
        delete(tables.contents).where(
            tables.contents.c.transaction == transaction
        )
    )
    connection.execute(
        delete(tables.movements).where(
            tables.movements.c.transaction == transaction
        )
    )
    connection.execute(
        delete(tables.handed_in).where(
            tables.handed_in.c.transaction == transaction
        )
    )
    messages.delete_about(connection, transaction)
    requests.forget_body(connection, transaction)
    put_off(connection, transaction, None)


def forget_amounts(connection: Connection, before: datetime) -> None:
    """What erased deals cost.

    It counts towards the limits of a mandate until its period ends.
    """
    connection.execute(
        delete(tables.commitments).where(
            tables.commitments.c.signed_at < before,
            tables.commitments.c.transaction.in_(
                select(tables.erasures.c.transaction)
            ),
        )
    )


def remember(
    connection: Connection, transaction: TransactionId, now: datetime
) -> None:
    """Note that this deal has to be erased, now or as soon as it has ended."""
    connection.execute(
        upsert(tables.erasures)
        .values(transaction=transaction, at=now)
        .on_conflict_do_nothing()
    )


def not_done(connection: Connection) -> list[TransactionId]:
    """Deals that must be erased but still have their content.

    Only after a restore.
    """
    query = select(tables.erasures.c.transaction).join(
        tables.contents,
        tables.contents.c.transaction == tables.erasures.c.transaction,
    )
    return list(connection.execute(query).scalars())


def is_erased(connection: Connection, transaction: TransactionId) -> bool:
    """Whether this deal was erased or is noted for erasure."""
    found = select(tables.erasures.c.at).where(
        tables.erasures.c.transaction == transaction
    )
    return connection.execute(found).one_or_none() is not None


def was_party(
    connection: Connection, transaction: TransactionId, agent: AgentId
) -> bool:
    """Whether this deal was erased and the agent signed it or could have."""
    return (
        connection.execute(
            select(tables.erasures.c.at)
            .join(
                tables.transaction_parties,
                tables.transaction_parties.c.transaction
                == tables.erasures.c.transaction,
            )
            .where(
                tables.erasures.c.transaction == transaction,
                tables.transaction_parties.c.agent == agent,
            )
        ).one_or_none()
        is not None
    )


def due(connection: Connection, before: datetime) -> list[TransactionId]:
    """Deals with personal data that nobody can refund any more since then."""
    query = (
        select(tables.transactions.c.id)
        .where(tables.transactions.c.erase_from <= before)
        .order_by(tables.transactions.c.erase_from)
    )
    return list(connection.execute(query).scalars())


def put_off(
    connection: Connection, transaction: TransactionId, until: datetime | None
) -> None:
    """Set from when the deal can be erased. None means never."""
    connection.execute(
        update(tables.transactions)
        .where(tables.transactions.c.id == transaction)
        .values(erase_from=until)
    )


def holds_units(connection: Connection, transaction: TransactionId) -> bool:
    """Whether something is still in this deal's escrow."""
    query = select(tables.balances.c.total).where(
        tables.balances.c.owner == str(transaction),
        tables.balances.c.total > ZERO,
    )
    return connection.execute(query.limit(1)).one_or_none() is not None


def is_needed(connection: Connection, principal: PrincipalId) -> bool:
    """Whether the principal's deals still need to know who it is.

    That is while a deal that its agents signed still runs, or still has units
    in escrow. Offers that they did not
    sign do not count, or a stranger could prevent an erasure.
    """
    in_escrow = select(tables.balances.c.owner).where(
        tables.balances.c.owner == cast(tables.transactions.c.id, String),
        tables.balances.c.total > ZERO,
    )
    query = (
        select(tables.transactions.c.id)
        .join(
            tables.transaction_parties,
            tables.transaction_parties.c.transaction
            == tables.transactions.c.id,
        )
        .join(
            tables.agents,
            tables.agents.c.id == tables.transaction_parties.c.agent,
        )
        .where(
            tables.agents.c.principal == principal,
            tables.transaction_parties.c.signed,
            or_(tables.transactions.c.state.not_in(_ENDED), in_escrow.exists()),
        )
    )
    return connection.execute(query.limit(1)).first() is not None


def delete_drafts(connection: Connection, before: datetime, limit: int) -> int:
    """Delete drafts that ended unsigned before this time.

    Nobody but their author saw them.
    """
    later = tables.transactions.alias()
    found = list(
        connection.execute(
            select(tables.transactions.c.id)
            .where(
                tables.transactions.c.state == "cancelled",
                not_(tables.transactions.c.proposed),
                tables.transactions.c.ended_at < before,
                not_(
                    select(later.c.id)
                    .where(later.c.link_to == tables.transactions.c.id)
                    .exists()
                ),
            )
            .limit(limit)
        ).scalars()
    )
    for table in (
        tables.contents,
        tables.approvals,
        tables.transaction_parties,
    ):
        connection.execute(delete(table).where(table.c.transaction.in_(found)))
    requests.forget(connection, found)
    connection.execute(
        delete(tables.transactions).where(tables.transactions.c.id.in_(found))
    )
    return len(found)


def erase_identity(connection: Connection, principal: PrincipalId) -> None:
    """Delete everything that says who a principal and its agents are.

    Nobody can then tell who their IDs belonged to, or act for them.
    """
    mine = (
        select(tables.agents.c.id)
        .where(tables.agents.c.principal == principal)
        .scalar_subquery()
    )
    subjects = (
        select(tables.logins.c.subject)
        .where(tables.logins.c.principal == principal)
        .scalar_subquery()
    )
    connection.execute(
        update(tables.keys)
        .where(tables.keys.c.agent.in_(mine))
        .values(active=False)
    )
    connection.execute(
        delete(tables.mandates).where(tables.mandates.c.agent.in_(mine))
    )
    messages.delete_of(connection, principal)
    connection.execute(
        delete(tables.joins).where(tables.joins.c.login.in_(subjects))
    )
    connection.execute(
        delete(tables.logins).where(
            or_(
                tables.logins.c.principal == principal,
                tables.logins.c.agent.in_(mine),
            )
        )
    )
    connection.execute(
        update(tables.agents)
        .where(tables.agents.c.principal == principal)
        .values(name=_ERASED, listed=False)
    )
