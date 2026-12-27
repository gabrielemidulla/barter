"""Rules for deals that replace, follow or reverse an earlier one."""

from datetime import datetime

from transactor.core.deal import Deal, PlannedHold
from transactor.core.facts import LinkedFacts
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    Committing,
    Draft,
    Proposed,
    RolledBack,
    Stuck,
)
from transactor.protocol.amounts import ZERO
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import RoleName, TransactionId


def link_allows(deal: Deal, linked: LinkedFacts | None, now: datetime) -> bool:
    """Whether the deal's link, or the lack of one, is allowed.

    Args:
        deal: The deal that is signed or committed.
        linked: The deal that the link names, or None if none was found.
        now: The current time.
    """
    link = deal.envelope.link
    if not _right_kind(deal, None if link is None else link.kind):
        return False
    if link is None:
        return linked is None and not _uses_escrow(deal)
    if (
        linked is None
        or linked.transaction.deal.envelope.transaction != link.transaction
    ):
        return False
    # Nobody can pose as the seller of an order they did not sell.
    if taken_role(deal, linked.transaction.deal) is not None:
        return False
    match link.kind:
        case LinkKind.REPLACES:
            allowed = _can_replace(deal, linked)
        case LinkKind.FOLLOWS:
            allowed = _can_follow(deal, linked)
        case LinkKind.REVERSES:
            allowed = _can_reverse(deal, linked, now)
    return allowed and _escrow_allows(deal, linked, now)


def _right_kind(deal: Deal, kind: LinkKind | None) -> bool:
    """A refund must be linked as a refund, or its limits go unchecked."""
    if deal.continues is not None:
        return kind is deal.continues
    return kind is not LinkKind.REVERSES


def taken_role(deal: Deal, original: Deal) -> RoleName | None:
    """A role that has to stay with the owner that has it in the original deal.

    Its agent can change. Otherwise nobody could finish what a lost agent has
    begun.
    """
    before = {
        party.role: party.principal for party in original.envelope.parties
    }
    return next(
        (
            each.role
            for each in deal.envelope.parties
            if before.get(each.role, each.principal) != each.principal
        ),
        None,
    )


def _can_replace(deal: Deal, linked: LinkedFacts) -> bool:
    original = linked.transaction
    if deal.envelope.agents != original.deal.envelope.agents:
        return False
    if linked.replaced_by not in {None, deal.envelope.transaction}:
        return False
    match original:
        case Proposed() | Accepted() | Cancelled() | RolledBack():
            return True
        case Draft() | Committing() | Stuck() | Committed():
            return False


def _can_follow(deal: Deal, linked: LinkedFacts) -> bool:
    original = linked.transaction
    if not isinstance(original, Committed):
        return False
    # Units still in escrow must always be able to leave, even after a refund.
    if _fully_reversed(original, linked) and not _uses_escrow(deal):
        return False
    return (
        original.deal.public
        or deal.envelope.principals <= original.deal.envelope.principals
    )


def _can_reverse(deal: Deal, linked: LinkedFacts, now: datetime) -> bool:
    original = linked.transaction
    if not isinstance(original, Committed) or _fully_reversed(original, linked):
        return False
    if deal.envelope.template.name != original.deal.reversed_by:
        return False
    if not deal.envelope.principals <= original.deal.envelope.principals:
        return False
    if not original.deal.refundable(original.ended_at, now):
        return False
    moved = original.deal.plan.moved()
    return all(
        linked.returned.get(thing, ZERO) + quantity <= moved.get(thing, ZERO)
        for thing, quantity in deal.plan.moved().items()
    )


def _fully_reversed(original: Committed, linked: LinkedFacts) -> bool:
    """Nothing is left to return.

    A listing moves nothing, so one reversal closes it.
    """
    return linked.reversals > 0 and all(
        linked.returned.get(thing, ZERO) >= quantity
        for thing, quantity in original.deal.plan.moved().items()
    )


def _uses_escrow(deal: Deal) -> bool:
    return any(
        isinstance(hold.source.owner, TransactionId) for hold in deal.plan.holds
    )


def _escrow_allows(deal: Deal, linked: LinkedFacts, now: datetime) -> bool:
    """Units leave escrow only as the original deal's signed terms say."""
    original = linked.transaction.deal
    rules = [
        (hold.asset, rule)
        for hold in original.plan.holds
        for rule in hold.escrow
    ]

    def allowed(hold: PlannedHold) -> bool:
        return hold.source.owner == original.envelope.transaction and any(
            asset == hold.asset
            and rule.to == hold.target.owner
            and set(rule.signers) <= deal.envelope.principals
            and (rule.not_before is None or now >= rule.not_before)
            for asset, rule in rules
        )

    return all(
        allowed(hold)
        for hold in deal.plan.holds
        if isinstance(hold.source.owner, TransactionId)
    )
