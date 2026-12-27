"""Locks everything a decision depends on, then loads it.

The order never changes: the deal, its linked deal, the template, the agents,
the accounts, and last of all the end of the log. Links only point to older
deals, so two requests can never wait for each other.
"""

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import Connection, select

from transactor.core.facts import Facts, LinkedFacts, PartyFacts, Thing
from transactor.core.states import Accepted, Draft, Proposed, Transaction
from transactor.protocol.amounts import ZERO, Amount
from transactor.protocol.envelope import LinkKind, TemplateRef
from transactor.protocol.ids import AgentId
from transactor.server.storage import deals, identity, ledger, tables


def load(
    connection: Connection, state: Transaction, clock: Callable[[], datetime]
) -> Facts:
    """The deal itself must already be locked."""
    deal = state.deal
    linked = _linked(connection, state)
    enabled = _lock_template(connection, deal.envelope.template)
    identity.lock_agents(connection, deal.envelope.agents)
    accounts = ledger.load(
        connection, ledger.slots_of(deal), lock=isinstance(state, Accepted)
    )
    # The clock is read after waiting for the locks, so waiting cannot beat a
    # deadline.
    now = clock()
    return Facts(
        now=now,
        parties={
            agent: _party(connection, state, agent, linked, now)
            for agent in deal.envelope.agents
        },
        ledger=accounts,
        template_enabled=enabled,
        linked=linked,
    )


def _linked(connection: Connection, state: Transaction) -> LinkedFacts | None:
    link, this = state.deal.envelope.link, state.deal.envelope.transaction
    if link is None:
        return None
    # Followers only need the original to stay as it is, so many can go at the
    # same time.
    original = deals.lock(
        connection, link.transaction, shared=link.kind is LinkKind.FOLLOWS
    )
    if original is None:
        return None
    returned: dict[Thing, Amount] = {}
    reversals = deals.reversals_of(connection, link.transaction, but_not=this)
    for reversal in reversals:
        for thing, quantity in reversal.deal.plan.moved().items():
            returned[thing] = returned.get(thing, ZERO) + quantity
    return LinkedFacts(
        transaction=original,
        returned=returned,
        reversals=len(reversals),
        replaced_by=deals.replaced_by(
            connection, link.transaction, but_not=this
        ),
    )


def _lock_template(connection: Connection, template: TemplateRef) -> bool:
    return connection.execute(
        select(tables.templates.c.enabled)
        .where(
            tables.templates.c.name == template.name,
            tables.templates.c.version == template.version,
        )
        .with_for_update(read=True)
    ).scalar_one()


def _party(
    connection: Connection,
    state: Transaction,
    agent: AgentId,
    linked: LinkedFacts | None,
    now: datetime,
) -> PartyFacts:
    envelope = state.deal.envelope
    mandate = identity.active_mandate(connection, agent)
    leave_out = {envelope.transaction}
    if (
        isinstance(state, Draft)
        and linked is not None
        and envelope.link is not None
        and envelope.link.kind is LinkKind.REPLACES
        and isinstance(linked.transaction, Proposed | Accepted)
    ):
        leave_out.add(envelope.link.transaction)
    signed_at = deals.first_signatures(state).get(agent, now)
    return PartyFacts(
        key=identity.active_key(connection, agent),
        mandate=mandate,
        used=(
            {}
            if mandate is None
            else identity.used(connection, mandate, signed_at, leave_out)
        ),
        approved=identity.is_approved(connection, agent, envelope.hash()),
    )
