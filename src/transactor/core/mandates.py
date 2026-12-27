"""What a principal allows its agent to agree to."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from transactor.core.deal import Deal
from transactor.protocol import api
from transactor.protocol.amounts import ZERO, Amount, Money
from transactor.protocol.base import Struct, Timestamp
from transactor.protocol.canonical import Digest, Salt
from transactor.protocol.ids import (
    AgentId,
    Currency,
    MandateId,
    PrincipalId,
    TemplateName,
)


class Period(StrEnum):
    """The length of time that a period limit counts over."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"

    def start(self, time: datetime) -> datetime:
        """The start of the period this time falls in, in UTC.

        Weeks start on Monday.
        """
        day = time.astimezone(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        match self:
            case Period.DAY:
                return day
            case Period.WEEK:
                return day - timedelta(days=day.weekday())
            case Period.MONTH:
                return day.replace(day=1)

    def end(self, time: datetime) -> datetime:
        """When the next period starts."""
        # No month is longer than 31 days, so this always lands in the next
        # period.
        longest = {Period.DAY: 1, Period.WEEK: 7, Period.MONTH: 31}[self]
        return self.start(self.start(time) + timedelta(days=longest))


class Limit(Struct):
    """The most an agent may commit in one currency.

    Attributes:
        approval_above: A person must approve a deal that commits more than
            this.
    """

    currency: Currency
    per_deal: Amount
    per_period: Amount
    approval_above: Amount | None = None


class Mandate(Struct):
    """What an owner lets one agent agree to.

    It has at most one limit per currency.

    Attributes:
        templates: The kinds of deal it covers.
        counterparties: The owners the agent may deal with. None allows anyone.
    """

    id: MandateId
    principal: PrincipalId
    agent: AgentId
    templates: tuple[TemplateName, ...]
    counterparties: tuple[PrincipalId, ...] | None = None
    limits: tuple[Limit, ...]
    period: Period
    expires_at: Timestamp
    salt: Salt = Field(description="Shared only with the mandate's own side")

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len({limit.currency for limit in self.limits}) != len(self.limits):
            raise ValueError("each currency can have only one limit")
        return self

    def hash(self) -> Digest:
        """The salted hash that signed statements name."""
        content = self.model_dump(mode="json", exclude={"salt"})
        return api.mandate_hash(content, self.salt)

    def limit(self, currency: Currency) -> Limit | None:
        """The limit for a currency, or None if there is none."""
        return next(
            (limit for limit in self.limits if limit.currency == currency), None
        )


def allows_contact(mandate: Mandate, other: PrincipalId, now: datetime) -> bool:
    """Whether the agent may exchange offers with this owner.

    Whoever may only deal with some owners also hears and says nothing outside
    of them. An expired mandate allows nobody.
    """
    known = mandate.counterparties
    return now < mandate.expires_at and (
        known is None or other == mandate.principal or other in known
    )


def objection(
    mandate: Mandate, deal: Deal, used: Mapping[Currency, Amount], now: datetime
) -> str | None:
    """Why the mandate does not cover this deal, or None if it does.

    Only the mandate's own agent may read this, because it tells the limits.
    `used` is what the agent has already signed in the same period, without this
    deal.
    """
    signer = deal.envelope.party(mandate.agent)
    if signer is None or signer.principal != mandate.principal:
        return "it is for another agent"
    if now >= mandate.expires_at:
        return "it has expired"
    if deal.envelope.template.name not in mandate.templates:
        return f"it does not cover {deal.envelope.template.name} deals"
    others = _counterparties(deal) - {mandate.principal}
    if mandate.counterparties is not None and not others <= set(
        mandate.counterparties
    ):
        return "it does not cover deals with this partner"
    for currency, amount in _totals(
        deal.plan.committed_by(mandate.agent)
    ).items():
        limit = mandate.limit(currency)
        if limit is None:
            return f"it does not cover {currency}"
        if amount > limit.per_deal:
            return (
                f"one deal can count for at most {limit.per_deal} {currency}, "
                f"and this one counts for {amount}"
            )
        before = used.get(currency, ZERO)
        if before + amount > limit.per_period:
            return (
                f"all deals of one {mandate.period} can count for at most"
                f" {limit.per_period} {currency}. The others already count for"
                f" {before}, and this one for {amount}"
            )
    return None


def needs_approval(mandate: Mandate, deal: Deal) -> bool:
    """Whether a person must approve this deal first."""
    for currency, amount in _totals(
        deal.plan.committed_by(mandate.agent)
    ).items():
        limit = mandate.limit(currency)
        if (
            limit
            and limit.approval_above is not None
            and amount > limit.approval_above
        ):
            return True
    return False


def _counterparties(deal: Deal) -> frozenset[PrincipalId]:
    """Everyone who signs, and everyone who receives units.

    Units already in escrow are left out: who can receive those was agreed
    earlier.
    """
    receivers: set[PrincipalId] = set()
    for hold in deal.plan.holds:
        if isinstance(hold.source.owner, PrincipalId):
            receivers.update(rule.to for rule in hold.escrow)
            if isinstance(hold.target.owner, PrincipalId):
                receivers.add(hold.target.owner)
    return deal.envelope.principals | receivers


def _totals(amounts: tuple[Money, ...]) -> dict[Currency, Amount]:
    totals: dict[Currency, Amount] = {}
    for money in amounts:
        totals[money.currency] = totals.get(money.currency, ZERO) + money.amount
    return totals
