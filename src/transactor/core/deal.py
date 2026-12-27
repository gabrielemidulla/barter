"""A deal as the core sees it: the signed envelope, and exactly what a commit will do."""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field, JsonValue

from transactor.core.ledger import AccountId, AssetId
from transactor.protocol.amounts import ZERO, Amount, Money
from transactor.protocol.envelope import Content, Envelope, LinkKind
from transactor.protocol.ids import (
    AgentId,
    Currency,
    Name,
    PrincipalId,
    ServiceName,
    TemplateName,
)
from transactor.protocol.struct import Struct, Timestamp


class Moved(Struct):
    """Something a deal moves. Refunds are limited separately for each thing."""

    thing: AssetId | Currency
    quantity: Amount


class EscrowRule(Struct):
    """Who can take units out of escrow, for whom, and from when."""

    signers: tuple[PrincipalId, ...] = Field(min_length=1)
    to: PrincipalId
    not_before: Timestamp | None = None


class PlannedHold(Struct):
    """Reserve units at commit, then move them when everything else has succeeded."""

    kind: Literal["hold"] = "hold"
    asset: AssetId
    quantity: Amount
    source: AccountId
    target: AccountId
    escrow: tuple[EscrowRule, ...] = ()

    @property
    def moves(self) -> tuple[Moved, ...]:
        return (Moved(thing=self.asset, quantity=self.quantity),)


class PlannedCall(Struct):
    """One action at an outside service."""

    kind: Literal["call"] = "call"
    service: ServiceName
    operation: Name
    request: dict[str, JsonValue]
    final: bool
    """It cannot be undone, so it always runs last."""
    wait_at_most_seconds: int = Field(gt=0)
    moves: tuple[Moved, ...]


class Commitment(Struct):
    agent: AgentId
    amounts: tuple[Money, ...]


class Condition(Struct):
    """The party must have at least this much free when it signs, and again at commit."""

    agent: AgentId
    account: AccountId
    asset: AssetId
    at_least: Amount


MOST_CALLS = 20
"""In one deal. After a restore, a service has to be asked about each one."""


class Plan(Struct):
    """The preview: everything a commit will do, in order. Its hash is signed."""

    holds: tuple[PlannedHold, ...] = ()
    calls: tuple[PlannedCall, ...] = Field(default=(), max_length=MOST_CALLS)
    commitments: tuple[Commitment, ...] = ()
    conditions: tuple[Condition, ...] = ()

    def committed_by(self, agent: AgentId) -> tuple[Money, ...]:
        return tuple(
            money for item in self.commitments if item.agent == agent for money in item.amounts
        )

    def committed_to(self, agent: AgentId, currency: Currency) -> Amount:
        """How much of one currency an agent commits."""
        total = ZERO
        for money in self.committed_by(agent):
            if money.currency == currency:
                total += money.amount
        return total

    def moved(self) -> dict[AssetId | Currency, Amount]:
        """The total of each thing this plan moves."""
        totals: dict[AssetId | Currency, Amount] = {}
        for effect in (*self.holds, *self.calls):
            for move in effect.moves:
                totals[move.thing] = totals.get(move.thing, ZERO) + move.quantity
        return totals


class Deal(Struct):
    envelope: Envelope
    plan: Plan
    content: Content
    public: bool = False
    """Anyone may see it and follow it."""
    continues: LinkKind | None = None
    """This kind of deal only makes sense with this link to an earlier one."""
    reversed_by: TemplateName | None = None
    refund_seconds: int | None = None
    """How long after commit it can be reversed. None means there is no limit."""

    personal: bool = False
    """Its terms contain personal data, so what it said is erased after a while."""

    def expired(self, now: datetime) -> bool:
        return now >= self.envelope.expires_at

    def refundable(self, committed_at: datetime, now: datetime) -> bool:
        if self.refund_seconds is None:
            return True
        return now < committed_at + timedelta(seconds=self.refund_seconds)
