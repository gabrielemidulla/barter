"""A deal as the core sees it.

The signed envelope, and exactly what a commit will do.
"""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field, JsonValue

from transactor.core.ledger import AccountId, AssetId
from transactor.protocol.amounts import ZERO, Amount, Money
from transactor.protocol.base import Struct, Timestamp
from transactor.protocol.envelope import Content, Envelope, LinkKind
from transactor.protocol.ids import (
    AgentId,
    Currency,
    Name,
    PrincipalId,
    ServiceName,
    TemplateName,
)


class Moved(Struct):
    """Something a deal moves. Refunds are limited separately for each thing."""

    thing: AssetId | Currency
    quantity: Amount


class EscrowRule(Struct):
    """Who can take units out of escrow, for whom, and from when.

    Attributes:
        signers: All of them must sign.
        to: Who receives the units.
    """

    signers: tuple[PrincipalId, ...] = Field(min_length=1)
    to: PrincipalId
    not_before: Timestamp | None = None


class PlannedHold(Struct):
    """Units that a commit moves.

    They are reserved at commit, and move when everything else has succeeded.

    Attributes:
        escrow: The rules for taking the units out again, if the target is an
            escrow account.
    """

    kind: Literal["hold"] = "hold"
    asset: AssetId
    quantity: Amount
    source: AccountId
    target: AccountId
    escrow: tuple[EscrowRule, ...] = ()

    @property
    def moves(self) -> tuple[Moved, ...]:
        """What this hold moves."""
        return (Moved(thing=self.asset, quantity=self.quantity),)


class PlannedCall(Struct):
    """One action at an outside service.

    Attributes:
        final: It cannot be undone, so it always runs last.
        moves: What the call moves.
    """

    kind: Literal["call"] = "call"
    service: ServiceName
    operation: Name
    request: dict[str, JsonValue]
    final: bool
    wait_at_most_seconds: int = Field(gt=0)
    moves: tuple[Moved, ...]


class Commitment(Struct):
    """What an agent commits. Mandates are checked against it."""

    agent: AgentId
    amounts: tuple[Money, ...]


class Condition(Struct):
    """Units that a party must have free.

    Checked when it signs, and again at commit.
    """

    agent: AgentId
    account: AccountId
    asset: AssetId
    at_least: Amount


# In one deal. After a restore, a service has to be asked about each one.
MOST_CALLS = 20


class Plan(Struct):
    """The preview: everything a commit will do, in order.

    Its hash is signed.
    """

    holds: tuple[PlannedHold, ...] = ()
    calls: tuple[PlannedCall, ...] = Field(default=(), max_length=MOST_CALLS)
    commitments: tuple[Commitment, ...] = ()
    conditions: tuple[Condition, ...] = ()

    def committed_by(self, agent: AgentId) -> tuple[Money, ...]:
        """All the amounts that an agent commits."""
        return tuple(
            money
            for item in self.commitments
            if item.agent == agent
            for money in item.amounts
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
                totals[move.thing] = (
                    totals.get(move.thing, ZERO) + move.quantity
                )
        return totals


class Deal(Struct):
    """The signed envelope, the plan, and the rules for later deals.

    Attributes:
        public: Anyone may see it and follow it.
        continues: This kind of deal only makes sense with this link to an
            earlier one.
        reversed_by: The kind of deal that gives everything back.
        refund_seconds: How long after commit it can be reversed. None means
            there is no limit.
        personal: Its terms contain personal data, so what it said is erased
            after a while.
    """

    envelope: Envelope
    plan: Plan
    content: Content
    public: bool = False
    continues: LinkKind | None = None
    reversed_by: TemplateName | None = None
    refund_seconds: int | None = None

    personal: bool = False

    def expired(self, now: datetime) -> bool:
        """Whether the deadline has passed."""
        return now >= self.envelope.expires_at

    def refundable(self, committed_at: datetime, now: datetime) -> bool:
        """Whether the refund period is still open at `now`."""
        if self.refund_seconds is None:
            return True
        return now < committed_at + timedelta(seconds=self.refund_seconds)
