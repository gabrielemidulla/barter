"""Small templates for testing the rules, and the exchange without a database.

These templates are simpler than the ones that come with the framework, and
`UnlockWork` lets the terms say who gets the units, so that tests can ask for
the wrong thing.
"""

from collections.abc import Sequence
from datetime import timedelta

from transactor.core.mandates import Limit, Mandate, Period
from transactor.core.template import (
    OPERATOR,
    Account,
    Action,
    Asset,
    Escrow,
    Move,
    OriginalEscrow,
    Request,
    Template,
    Terms,
    Unlock,
)
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.base import AnyTimestamp
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import (
    AgentId,
    AssetId,
    AssetName,
    Currency,
    MandateId,
    PrincipalId,
    RoleName,
    TemplateName,
)
from transactor.protocol.keys import PrivateKey
from transactor.simulation.template_check.memory_exchange import (
    EXCHANGE,
    LONGEST_CALL,
    NOW,
    OPERATOR_ID,
    SALT,
    SERVICE,
    Agent,
    Exchange,
)
from transactor.templates.purchase_order import (
    BUYER,
    SELLER,
    SOLD,
    SPENT,
    OrderTerms,
    PurchaseOrder,
    Refund,
    RefundTerms,
)

__all__ = [
    "BUYER",
    "EXCHANGE",
    "LONGEST_CALL",
    "OPERATOR_ID",
    "SELLER",
    "SERVICE",
    "SOLD",
    "SPENT",
    "Exchange",
    "OrderTerms",
    "PurchaseOrder",
    "Refund",
]


EUR = Currency("EUR")
SENSOR, CREDITS, BUDGET = (
    AssetName("sensor"),
    AssetName("credits"),
    AssetName("budget-eur"),
)


class WorkTerms(Terms):
    credits: Amount
    deadline: AnyTimestamp


class PaidWork(Template[WorkTerms]):
    """Credits wait in escrow until the buyer confirms.

    Or the buyer reclaims them after the deadline.
    """

    name = TemplateName("paid-work")
    about = "For tests."
    version = 1
    initiator = BUYER
    others = (SELLER,)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    def terms(self) -> type[WorkTerms]:
        return WorkTerms

    def actions(self, request: Request[WorkTerms]) -> Sequence[Action]:
        rules = (
            Unlock((BUYER,), to=SELLER),
            Unlock((BUYER,), to=BUYER, not_before=request.terms.deadline),
        )
        credits_ = Asset(OPERATOR, CREDITS)
        return [
            Move(
                credits_,
                request.terms.credits,
                Account(BUYER),
                to=Escrow(rules),
            )
        ]


class UnlockTerms(Terms):
    credits: Amount
    to: RoleName


class UnlockWork(Template[UnlockTerms]):
    """The buyer signs alone.

    The seller of the original deal can still be paid.
    """

    continues = LinkKind.FOLLOWS

    name = TemplateName("unlock-work")
    about = "For tests."
    version = 1
    initiator = BUYER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    def terms(self) -> type[UnlockTerms]:
        return UnlockTerms

    def actions(self, request: Request[UnlockTerms]) -> Sequence[Action]:
        terms = request.terms
        target = Account(terms.to)
        return [
            Move(
                Asset(OPERATOR, CREDITS),
                terms.credits,
                OriginalEscrow(),
                to=target,
            )
        ]


class ListingTerms(Terms):
    item: AssetName


class Listing(Template[ListingTerms]):
    name = TemplateName("listing")
    about = "For tests."
    version = 1
    initiator = SELLER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)
    public = True
    reversed_by = TemplateName("close-listing")

    @property
    def terms(self) -> type[ListingTerms]:
        return ListingTerms

    def actions(self, request: Request[ListingTerms]) -> Sequence[Action]:
        del request
        return ()


class CloseListing(Listing):
    continues = LinkKind.REVERSES
    name = TemplateName("close-listing")
    about = "For tests."
    public = False
    reversed_by = None


ALL_TEMPLATES = tuple(
    t.name
    for t in (
        PurchaseOrder,
        Refund,
        PaidWork,
        UnlockWork,
        Listing,
        CloseListing,
    )
)


def make_agent(
    name: str, per_deal: str = "1500", per_period: str = "3000"
) -> Agent:
    agent, principal = AgentId(f"agt_{name}"), PrincipalId(f"prn_{name}")
    mandate = Mandate(
        id=MandateId(f"mnd_{name}"),
        principal=principal,
        agent=agent,
        templates=ALL_TEMPLATES,
        limits=(
            Limit(
                asset=EUR,
                per_deal=Amount(per_deal),
                per_period=Amount(per_period),
            ),
            Limit(
                asset=AssetId.of(PrincipalId("prn_operator"), CREDITS),
                per_deal=Amount(per_deal),
                per_period=Amount(per_period),
            ),
        ),
        period=Period.MONTH,
        expires_at=NOW + timedelta(days=365),
        salt=SALT,
    )
    return Agent(agent, principal, PrivateKey.generate(), mandate)


def order(quantity: str = "50", price: str = "27") -> OrderTerms:
    return OrderTerms(
        item=SENSOR,
        quantity=Amount(quantity),
        unit_price=Money(amount=Amount(price), currency=EUR),
    )


def giving_back(quantity: str, money: str) -> RefundTerms:
    return RefundTerms(quantity=Amount(quantity), amount=Amount(money))
