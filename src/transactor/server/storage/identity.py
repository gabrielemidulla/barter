"""Agents, their keys, their mandates and their principals' approvals."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as upsert

from transactor.core.mandates import Mandate
from transactor.protocol.amounts import Amount
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import (
    AgentId,
    AnyAsset,
    PrincipalId,
    TransactionId,
)
from transactor.protocol.keys import PublicKey
from transactor.server.storage import tables


@dataclass(frozen=True, slots=True)
class AgentRow:
    """One agent and the principal it acts for."""

    id: AgentId
    principal: PrincipalId
    name: str


def find_agents(
    connection: Connection, ids: Iterable[AgentId]
) -> dict[AgentId, AgentRow]:
    """Those of these agents that exist, by ID."""
    rows = connection.execute(
        select(tables.agents).where(tables.agents.c.id.in_(list(ids)))
    )
    return {row.id: AgentRow(row.id, row.principal, row.name) for row in rows}


def lock_agents(connection: Connection, ids: Iterable[AgentId]) -> None:
    """Covers an agent's key, mandate, approvals and used limits.

    Two deals that need the same limit therefore run one after the other.
    """
    connection.execute(
        select(tables.agents.c.id)
        .where(tables.agents.c.id.in_(sorted(ids)))
        .order_by(tables.agents.c.id)
        .with_for_update(key_share=True)
    ).all()


def revoking(connection: Connection, agent: AgentId) -> str | None:
    """Why this agent's deals are being cancelled, if they are."""
    return connection.execute(
        select(tables.agents.c.revoking).where(tables.agents.c.id == agent)
    ).scalar_one()


def start_revoking(connection: Connection, agent: AgentId, reason: str) -> None:
    """Note that the agent's open deals have to be cancelled."""
    connection.execute(
        update(tables.agents)
        .where(tables.agents.c.id == agent)
        .values(revoking=reason)
    )


def stop_revoking(connection: Connection, agent: AgentId) -> None:
    """Note that all of the agent's deals were cancelled."""
    connection.execute(
        update(tables.agents)
        .where(tables.agents.c.id == agent)
        .values(revoking=None)
    )


def active_key(connection: Connection, agent: AgentId) -> PublicKey | None:
    """The key the agent signs with now, or None."""
    return connection.execute(
        select(tables.keys.c.key).where(
            tables.keys.c.agent == agent, tables.keys.c.active
        )
    ).scalar_one_or_none()


def key_exists(connection: Connection, key: PublicKey) -> bool:
    """Whether this key was ever added, for any agent."""
    return (
        connection.execute(
            select(tables.keys.c.id).where(tables.keys.c.id == key.id)
        ).one_or_none()
        is not None
    )


def add_key(
    connection: Connection, agent: AgentId, key: PublicKey, now: datetime
) -> None:
    """Add a key as the agent's active one."""
    connection.execute(
        insert(tables.keys).values(
            id=key.id, agent=agent, key=key, active=True, created_at=now
        )
    )


def retire_key(connection: Connection, agent: AgentId) -> None:
    """Make all of the agent's keys inactive."""
    connection.execute(
        update(tables.keys)
        .where(tables.keys.c.agent == agent)
        .values(active=False)
    )


def active_mandate(connection: Connection, agent: AgentId) -> Mandate | None:
    """The mandate in force for the agent, or None."""
    return connection.execute(
        select(tables.mandates.c.mandate).where(
            tables.mandates.c.agent == agent, tables.mandates.c.active
        )
    ).scalar_one_or_none()


def add_mandate(
    connection: Connection, mandate: Mandate, now: datetime
) -> None:
    """Add a mandate as the agent's active one."""
    connection.execute(
        insert(tables.mandates).values(
            id=mandate.id,
            agent=mandate.agent,
            mandate=mandate,
            active=True,
            created_at=now,
        )
    )


def retire_mandate(connection: Connection, agent: AgentId) -> None:
    """Make all of the agent's mandates inactive."""
    connection.execute(
        update(tables.mandates)
        .where(tables.mandates.c.agent == agent)
        .values(active=False)
    )


def used(
    connection: Connection,
    mandate: Mandate,
    at: datetime,
    but_not: Iterable[TransactionId],
) -> dict[AnyAsset, Amount]:
    """What the agent has signed in the period that contains `at`."""
    start = mandate.period.start(at)
    rows = connection.execute(
        select(
            tables.commitments.c.asset, func.sum(tables.commitments.c.amount)
        )
        .where(
            tables.commitments.c.agent == mandate.agent,
            tables.commitments.c.counts,
            tables.commitments.c.signed_at >= start,
            tables.commitments.c.signed_at < mandate.period.end(at),
            tables.commitments.c.transaction.not_in(list(but_not)),
        )
        .group_by(tables.commitments.c.asset)
    )
    return dict(rows.all())


def is_approved(
    connection: Connection, agent: AgentId, envelope: Digest
) -> bool:
    """Whether the principal approved this envelope for the agent."""
    found = connection.execute(
        select(tables.approvals.c.approved_at).where(
            tables.approvals.c.agent == agent,
            tables.approvals.c.envelope == envelope,
        )
    ).scalar_one_or_none()
    return found is not None


def is_waiting(
    connection: Connection, agent: AgentId, envelope: Digest
) -> bool:
    """Whether an approval was asked for and not given yet."""
    found = connection.execute(
        select(tables.approvals.c.asked_at).where(
            tables.approvals.c.agent == agent,
            tables.approvals.c.envelope == envelope,
            tables.approvals.c.approved_at.is_(None),
        )
    ).scalar_one_or_none()
    return found is not None


def agents_waiting(connection: Connection) -> set[AgentId]:
    """The agents that wait for an approval of their owner."""
    return set(
        connection.scalars(
            select(tables.approvals.c.agent).where(
                tables.approvals.c.approved_at.is_(None)
            )
        )
    )


def ask_approval(
    connection: Connection,
    agent: AgentId,
    transaction: TransactionId,
    envelope: Digest,
    now: datetime,
) -> None:
    """Note that the agent waits for its principal's approval."""
    connection.execute(
        upsert(tables.approvals)
        .values(
            agent=agent,
            envelope=envelope,
            transaction=transaction,
            asked_at=now,
        )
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
        update(tables.approvals)
        .where(
            tables.approvals.c.agent == agent,
            tables.approvals.c.envelope == envelope,
            tables.approvals.c.transaction == transaction,
        )
        .values(approved_at=func.coalesce(tables.approvals.c.approved_at, now))
    )
    return done.rowcount == 1
