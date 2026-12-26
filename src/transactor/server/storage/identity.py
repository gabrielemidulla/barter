"""Agents, their keys, their mandates and their principals' approvals."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as upsert

from transactor.core.mandates import Mandate
from transactor.protocol.amounts import Amount
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import AgentId, Currency, PrincipalId, TransactionId
from transactor.protocol.keys import PublicKey
from transactor.server.storage.tables import agents, approvals, commitments, keys, mandates


@dataclass(frozen=True, slots=True)
class AgentRow:
    id: AgentId
    principal: PrincipalId
    name: str


def find_agents(connection: Connection, ids: Iterable[AgentId]) -> dict[AgentId, AgentRow]:
    rows = connection.execute(select(agents).where(agents.c.id.in_(list(ids))))
    return {row.id: AgentRow(row.id, row.principal, row.name) for row in rows}


def lock_agents(connection: Connection, ids: Iterable[AgentId]) -> None:
    """Covers an agent's key, mandate, approvals and used limits.

    Two deals that need the same limit therefore run one after the other.
    """
    connection.execute(
        select(agents.c.id)
        .where(agents.c.id.in_(sorted(ids)))
        .order_by(agents.c.id)
        .with_for_update(key_share=True)
    ).all()


def revoking(connection: Connection, agent: AgentId) -> str | None:
    """Why this agent's deals are being cancelled, if they are."""
    return connection.execute(select(agents.c.revoking).where(agents.c.id == agent)).scalar_one()


def start_revoking(connection: Connection, agent: AgentId, reason: str) -> None:
    connection.execute(update(agents).where(agents.c.id == agent).values(revoking=reason))


def stop_revoking(connection: Connection, agent: AgentId) -> None:
    connection.execute(update(agents).where(agents.c.id == agent).values(revoking=None))


def active_key(connection: Connection, agent: AgentId) -> PublicKey | None:
    return connection.execute(
        select(keys.c.key).where(keys.c.agent == agent, keys.c.active)
    ).scalar_one_or_none()


def key_exists(connection: Connection, key: PublicKey) -> bool:
    return (
        connection.execute(select(keys.c.id).where(keys.c.id == key.id)).one_or_none() is not None
    )


def add_key(connection: Connection, agent: AgentId, key: PublicKey, now: datetime) -> None:
    connection.execute(
        insert(keys).values(id=key.id, agent=agent, key=key, active=True, created_at=now)
    )


def retire_key(connection: Connection, agent: AgentId) -> None:
    connection.execute(update(keys).where(keys.c.agent == agent).values(active=False))


def active_mandate(connection: Connection, agent: AgentId) -> Mandate | None:
    return connection.execute(
        select(mandates.c.mandate).where(mandates.c.agent == agent, mandates.c.active)
    ).scalar_one_or_none()


def add_mandate(connection: Connection, mandate: Mandate, now: datetime) -> None:
    connection.execute(
        insert(mandates).values(
            id=mandate.id, agent=mandate.agent, mandate=mandate, active=True, created_at=now
        )
    )


def retire_mandate(connection: Connection, agent: AgentId) -> None:
    connection.execute(update(mandates).where(mandates.c.agent == agent).values(active=False))


def used(
    connection: Connection,
    mandate: Mandate,
    at: datetime,
    but_not: Iterable[TransactionId],
) -> dict[Currency, Amount]:
    """What the agent has signed in the period that contains `at`."""
    start = mandate.period.start(at)
    rows = connection.execute(
        select(commitments.c.currency, func.sum(commitments.c.amount))
        .where(
            commitments.c.agent == mandate.agent,
            commitments.c.counts,
            commitments.c.signed_at >= start,
            commitments.c.signed_at < mandate.period.end(at),
            commitments.c.transaction.not_in(list(but_not)),
        )
        .group_by(commitments.c.currency)
    )
    return dict(rows.all())


def is_approved(connection: Connection, agent: AgentId, envelope: Digest) -> bool:
    found = connection.execute(
        select(approvals.c.approved_at).where(
            approvals.c.agent == agent, approvals.c.envelope == envelope
        )
    ).scalar_one_or_none()
    return found is not None


def is_waiting(connection: Connection, agent: AgentId, envelope: Digest) -> bool:
    found = connection.execute(
        select(approvals.c.asked_at).where(
            approvals.c.agent == agent,
            approvals.c.envelope == envelope,
            approvals.c.approved_at.is_(None),
        )
    ).scalar_one_or_none()
    return found is not None


def ask_approval(
    connection: Connection,
    agent: AgentId,
    transaction: TransactionId,
    envelope: Digest,
    now: datetime,
) -> None:
    connection.execute(
        upsert(approvals)
        .values(agent=agent, envelope=envelope, transaction=transaction, asked_at=now)
        .on_conflict_do_nothing()
    )


def approve(
    connection: Connection,
    agent: AgentId,
    transaction: TransactionId,
    envelope: Digest,
    now: datetime,
) -> bool:
    """False if nobody asked for this approval."""
    done = connection.execute(
        update(approvals)
        .where(
            approvals.c.agent == agent,
            approvals.c.envelope == envelope,
            approvals.c.transaction == transaction,
        )
        .values(approved_at=func.coalesce(approvals.c.approved_at, now))
    )
    return done.rowcount == 1
