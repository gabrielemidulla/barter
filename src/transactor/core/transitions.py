"""Every step a deal can take before and at commit.

Each function takes the current state and the facts, and returns what should
happen. It changes nothing itself.
"""

from datetime import datetime

from transactor.core import links, mandates
from transactor.core.deal import Deal
from transactor.core.decisions import (
    Decision,
    Problem,
    Refused,
    WaitsForApproval,
)
from transactor.core.facts import Facts, PartyFacts
from transactor.core.ledger import Hold, NotEnoughError, Transfer
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    Committing,
    Draft,
    Open,
    Proposed,
    Signatures,
)
from transactor.protocol.envelope import LinkKind, Suggestion
from transactor.protocol.ids import AgentId, PrincipalId
from transactor.protocol.receipts import RecordedSignature
from transactor.protocol.statements import (
    AGREEING,
    SignedStatement,
    StatementKind,
)

# What proposing or accepting can lead to.
type Agreement = (
    Decision[Proposed | Accepted | Cancelled] | Refused | WaitsForApproval
)


def propose(
    draft: Draft, agent: AgentId, signed: SignedStatement, facts: Facts
) -> Agreement:
    """The initiator signs its draft and offers it to the others.

    Returns:
        The new state, also naming an older offer that this one replaces. It is
        Cancelled if the deadline has passed. Refused or WaitsForApproval if the
        draft stays as it was.
    """
    deal = draft.deal
    if agent != deal.envelope.initiator:
        return Refused(Problem.NOT_YOUR_TURN)
    if not _reaches_all(deal, facts):
        return Refused(Problem.NOT_REACHABLE)
    decision = _agree(
        deal, (), agent, signed, kind=StatementKind.PROPOSE, facts=facts
    )
    link = deal.envelope.link
    if (
        isinstance(decision, Decision)
        and not isinstance(decision.state, Cancelled)
        and link is not None
        and link.kind is LinkKind.REPLACES
        and facts.linked is not None
        and isinstance(facts.linked.transaction, Proposed | Accepted)
    ):
        replaced = cancel(facts.linked.transaction, "replaced", facts.now).state
        return Decision(decision.state, replaced=replaced)
    return decision


def _reaches_all(deal: Deal, facts: Facts) -> bool:
    """An offer can say as much as a message.

    This way, the same agents are safe from it.
    """
    offering = deal.envelope.initiator
    principal = next(
        each.principal
        for each in deal.envelope.parties
        if each.agent == offering
    )
    return all(
        party.mandate is not None
        and mandates.allows_contact(party.mandate, principal, facts.now)
        for agent, party in facts.parties.items()
        if agent != offering
    )


def accept(
    offer: Proposed, agent: AgentId, signed: SignedStatement, facts: Facts
) -> Agreement:
    """Another party signs the same envelope.

    Returns:
        The deal is Accepted once every party has signed, and Proposed before
        that. It is Cancelled if the deadline has passed.
    """
    if agent in _signers(offer.signatures):
        return Refused(Problem.NOT_YOUR_TURN)
    return _agree(
        offer.deal,
        offer.signatures,
        agent,
        signed,
        kind=StatementKind.ACCEPT,
        facts=facts,
    )


def reject(
    offer: Proposed,
    agent: AgentId,
    signed: SignedStatement,
    facts: Facts,
    suggestion: Suggestion | None = None,
) -> Decision[Cancelled] | Refused:
    """An invited party says no.

    It can sign suggested terms, which bind nobody.

    Returns:
        The cancelled deal, or why the rejection was refused.
    """
    if signed.statement.suggestion != (
        suggestion.hash() if suggestion else None
    ):
        return Refused(Problem.WRONG_SIGNATURE)
    if agent in _signers(offer.signatures):
        return Refused(Problem.NOT_YOUR_TURN)
    return _back_out(
        offer,
        agent,
        signed,
        kind=StatementKind.REJECT,
        reason="rejected",
        facts=facts,
    )


def withdraw(
    state: Proposed | Accepted,
    agent: AgentId,
    signed: SignedStatement,
    facts: Facts,
) -> Decision[Cancelled] | Refused:
    """Any party can walk away until commit starts, even after accepting."""
    return _back_out(
        state,
        agent,
        signed,
        kind=StatementKind.WITHDRAW,
        reason="withdrawn",
        facts=facts,
    )


def commit(
    offer: Accepted, agent: AgentId, signed: SignedStatement, facts: Facts
) -> Decision[Committing | Committed | Cancelled] | Refused:
    """The initiator makes the deal binding. Every party is checked again.

    Returns:
        Committed at once if the deal only changes the ledger, or Committing if
        it calls outside services. Cancelled if a check fails now. Refused if
        the request itself is wrong.
    """
    deal = offer.deal
    if agent != deal.envelope.initiator:
        return Refused(Problem.NOT_YOUR_TURN)
    signature = _record(deal, agent, signed, StatementKind.COMMIT, facts)
    if isinstance(signature, Refused):
        return signature
    signatures = (*offer.signatures, signature)

    problem = _problem_at_commit(offer, facts)
    if problem is not None:
        return Decision(Cancelled(deal, signatures, problem, facts.now))

    holds = tuple(
        Hold(hold.asset, hold.source, hold.quantity) for hold in deal.plan.moves
    )
    try:
        facts.ledger.apply(holds)
    except NotEnoughError:
        # The same reason as for a condition, or it would show whose side fell
        # short.
        return Decision(
            Cancelled(deal, signatures, Problem.CONDITION, facts.now)
        )

    if deal.plan.calls:
        return Decision(
            Committing(deal, signatures), ledger=holds, start_worker=True
        )
    # Only moves: finished in one step.
    return Decision(
        Committed(deal, signatures, results=(), ended_at=facts.now),
        ledger=(*holds, *transfers(deal)),
    )


def expire(state: Open, now: datetime) -> Decision[Cancelled] | None:
    """Cancel a deal whose deadline has passed."""
    return (
        cancel(state, Problem.EXPIRED, now) if state.deal.expired(now) else None
    )


def cancel(state: Open, reason: str, now: datetime) -> Decision[Cancelled]:
    """Cancel a deal that is not yet committing.

    For a discarded draft, a revoked key or mandate, or a disabled template.
    """
    signatures = () if isinstance(state, Draft) else state.signatures
    return Decision(Cancelled(state.deal, signatures, reason, now))


def transfers(deal: Deal) -> tuple[Transfer, ...]:
    """What the holds become once the deal is committed."""
    return tuple(
        Transfer(hold.asset, hold.source, hold.target, hold.quantity)
        for hold in deal.plan.moves
    )


def _agree(
    deal: Deal,
    signatures: Signatures,
    agent: AgentId,
    signed: SignedStatement,
    *,
    kind: StatementKind,
    facts: Facts,
) -> Agreement:
    signature = _record(deal, agent, signed, kind, facts)
    if isinstance(signature, Refused):
        return signature
    if deal.expired(facts.now):
        return Decision(Cancelled(deal, signatures, Problem.EXPIRED, facts.now))
    if not facts.template_enabled:
        return Refused(Problem.TEMPLATE_DISABLED)

    party = facts.parties[agent]
    if party.mandate is None:
        return Refused(Problem.MANDATE, "there is none")
    if why := mandates.objection(party.mandate, deal, party.used, facts.now):
        return Refused(Problem.MANDATE, why)
    if not links.link_allows(deal, facts.linked, facts.now):
        return Refused(Problem.LINK)
    if not _conditions_met(deal, facts, only=agent):
        return Refused(Problem.CONDITION)
    if mandates.needs_approval(party.mandate, deal) and not party.approved:
        return WaitsForApproval()

    signatures = (*signatures, signature)
    if _signers(signatures) == deal.envelope.agents:
        return Decision(Accepted(deal, signatures))
    return Decision(Proposed(deal, signatures))


def _back_out(
    state: Proposed | Accepted,
    agent: AgentId,
    signed: SignedStatement,
    *,
    kind: StatementKind,
    reason: str,
    facts: Facts,
) -> Decision[Cancelled] | Refused:
    signature = _record(state.deal, agent, signed, kind, facts)
    if isinstance(signature, Refused):
        return signature
    signatures = (*state.signatures, signature)
    return Decision(Cancelled(state.deal, signatures, reason, facts.now))


def _record(
    deal: Deal,
    agent: AgentId,
    signed: SignedStatement,
    kind: StatementKind,
    facts: Facts,
) -> RecordedSignature | Refused:
    """Check who signed this step of this deal.

    The agent must use its active key and, to agree, its active mandate.
    """
    party = facts.parties.get(agent)
    if deal.envelope.party(agent) is None or party is None:
        return Refused(Problem.NOT_A_PARTY)
    statement = signed.statement
    if (
        party.key is None
        or statement.key != party.key.id
        or statement.envelope != deal.envelope.hash()
        or statement.kind is not kind
    ):
        return Refused(Problem.WRONG_SIGNATURE)
    if kind in AGREEING and (
        party.mandate is None or statement.mandate != party.mandate.hash()
    ):
        return Refused(Problem.MANDATE)
    return RecordedSignature(
        agent=agent,
        key=party.key,
        token=signed.token,
        recorded_at=facts.now,
        approved_by_principal=_approved(deal, party, kind),
    )


def _approved(deal: Deal, party: PartyFacts, kind: StatementKind) -> bool:
    return (
        kind in {StatementKind.PROPOSE, StatementKind.ACCEPT}
        and party.approved
        and party.mandate is not None
        and mandates.needs_approval(party.mandate, deal)
    )


def _problem_at_commit(offer: Accepted, facts: Facts) -> Problem | None:
    deal = offer.deal
    if deal.expired(facts.now):
        return Problem.EXPIRED
    if not facts.template_enabled:
        return Problem.TEMPLATE_DISABLED
    if any(facts.parties[agent].key is None for agent in deal.envelope.agents):
        return Problem.KEY_REVOKED
    if not all(
        _mandate_still_fits(offer, agent, facts)
        for agent in deal.envelope.agents
    ):
        return Problem.MANDATE
    if not links.link_allows(deal, facts.linked, facts.now):
        return Problem.LINK
    if not _owners_signed(deal):
        return Problem.NOT_ALLOWED
    if not _conditions_met(deal, facts):
        return Problem.CONDITION
    return None


def _mandate_still_fits(offer: Accepted, agent: AgentId, facts: Facts) -> bool:
    party = facts.parties[agent]
    if party.mandate is None:
        return False
    if mandates.objection(party.mandate, offer.deal, party.used, facts.now):
        return False
    approved = any(
        s.agent == agent and s.approved_by_principal for s in offer.signatures
    )
    return approved or not mandates.needs_approval(party.mandate, offer.deal)


def _owners_signed(deal: Deal) -> bool:
    """Units only leave an account whose owner is a party.

    Escrow has its own rules.
    """
    return all(
        hold.source.owner in deal.envelope.principals
        for hold in deal.plan.moves
        if isinstance(hold.source.owner, PrincipalId)
    )


def _conditions_met(
    deal: Deal, facts: Facts, only: AgentId | None = None
) -> bool:
    return all(
        facts.ledger.balance(item.account, item.asset).available
        >= item.at_least
        for item in deal.plan.conditions
        if only is None or item.agent == only
    )


def _signers(signatures: Signatures) -> frozenset[AgentId]:
    return frozenset(signature.agent for signature in signatures)
