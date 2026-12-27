"""A small market with scripted agents.

Shops sell. Buyers shop and order work.

They use every kind of deal that comes with the framework. They also haggle,
change their minds, forget to answer and ask for too much, because real agents
will.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from pydantic import JsonValue

from transactor.connector.views.deals import DealView
from transactor.protocol import base
from transactor.protocol.amounts import Amount
from transactor.protocol.envelope import Link, LinkKind
from transactor.protocol.ids import (
    AgentId,
    AssetId,
    AssetName,
    RoleName,
    TransactionId,
)
from transactor.simulation.fake_services import Fault
from transactor.simulation.runner import START, Participant, Simulation
from transactor.templates.listing import CloseListing, Listing
from transactor.templates.paid_work import (
    PaidWork,
    ReclaimPayment,
    ReleasePayment,
)
from transactor.templates.purchase_order import (
    FULFILMENT,
    PAYMENTS,
    PurchaseOrder,
    Refund,
)

TEMPLATES = (
    PurchaseOrder(),
    Refund(),
    PaidWork(),
    ReleasePayment(),
    ReclaimPayment(),
    Listing(),
    CloseListing(),
)
SERVICES = (PAYMENTS, FULFILMENT)
FAULTS = {
    Fault.FAIL: 0.03,
    Fault.LOSE_CALL: 0.03,
    Fault.LOSE_ANSWER: 0.03,
    Fault.TAKE_TIME: 0.05,
}
"""Far more trouble than a real service gives.

A short run then meets all of it.
"""

_BUYER, _SELLER = RoleName("buyer"), RoleName("seller")
_BUDGET, _CREDITS = AssetName("budget-eur"), AssetName("credits")
_ITEMS = ("sensor", "motor", "cable", "screen", "battery", "camera")
_MONTH, _WEEK, _DAY = timedelta(days=30), timedelta(days=7), timedelta(days=1)


def open_market(simulation: Simulation, agents: int) -> None:
    """Half of them sell, half of them buy."""
    for number in range(agents):
        if number % 2 == 0:
            simulation.add(
                f"shop-{number // 2 + 1}", Shop(), _mandate(simulation, "50000")
            )
        else:
            name = f"buyer-{number // 2 + 1}"
            mandate = _mandate(
                simulation, "1500", month="6000", ask_above="1000"
            )
            buyer = simulation.add(name, Buyer(), mandate, listed=False)
            simulation.give(buyer.principal, _CREDITS, Amount(1000))


def _mandate(
    simulation: Simulation,
    deal: str,
    *,
    month: str = "500000",
    ask_above: str | None = None,
) -> dict[str, JsonValue]:
    limit: dict[str, JsonValue] = {
        "asset": "EUR",
        "per_deal": deal,
        "per_period": month,
    }
    if ask_above is not None:
        limit["approval_above"] = ask_above
    credits_limit: dict[str, JsonValue] = {
        "asset": AssetId.of(simulation.exchange.operator, _CREDITS),
        "per_deal": deal,
        "per_period": month,
    }
    return {
        "templates": [template.name for template in TEMPLATES],
        "limits": [limit, credits_limit],
        "period": "month",
        "expires_at": base.write_time(
            simulation.clock.now + timedelta(days=3650)
        ),
    }


@dataclass
class _Trader:
    """What shops and buyers both do.

    They finish the deals they started, and answer the ones they were offered.

    Attributes:
        started: Their own deals that have not ended yet.
    """

    started: dict[TransactionId, None] = field(
        default_factory=dict[TransactionId, None]
    )

    def start(
        self, me: Participant, deal: DealView | None
    ) -> TransactionId | None:
        """Proposes a deal that was just created, and keeps track of it.

        Returns its id, or None if there is no deal.
        """
        if deal is None:
            return None
        self.started[deal.transaction] = None
        me.attempt(lambda: me.agent.propose(deal.transaction, deal.hash))
        return deal.transaction

    def finish(self, me: Participant) -> list[DealView]:
        """Take each started deal one step further.

        Returns those that have ended.
        """
        ended: list[DealView] = []
        for transaction in list(self.started):
            deal = me.agent.look(transaction)
            match deal.state:
                case "draft":  # The owner had to approve it first.
                    me.attempt(
                        lambda deal=deal: me.agent.propose(
                            deal.transaction, deal.hash
                        )
                    )
                case "accepted" if me.random.random() < 0.04:
                    me.attempt(
                        lambda deal=deal: me.agent.back_out(
                            deal.transaction, deal.hash
                        )
                    )
                case "accepted":
                    me.attempt(
                        lambda deal=deal: me.agent.commit(
                            deal.transaction, deal.hash, 0
                        )
                    )
                case "committed" | "cancelled" | "rolled-back":
                    del self.started[transaction]
                    ended.append(deal)
                case "proposed" | "committing" | "stuck":
                    pass
        return ended

    def offers(self, me: Participant) -> list[DealView]:
        """Deals that wait for this agent's answer."""
        found, _ = me.agent.deals("mine", ["proposed"], 0)
        waiting = [
            each.transaction
            for each in found
            if each.transaction not in self.started
        ]
        return [me.agent.look(transaction) for transaction in waiting]

    def accept(self, me: Participant, deal: DealView) -> None:
        """Accepts an offer. A refusal by the exchange is only counted."""
        me.attempt(lambda: me.agent.accept(deal.transaction, deal.hash))

    def reject(
        self,
        me: Participant,
        deal: DealView,
        terms: dict[str, JsonValue] | None,
    ) -> None:
        """Rejects an offer, and may suggest other terms."""
        me.attempt(lambda: me.agent.reject(deal.transaction, deal.hash, terms))


@dataclass
class Shop(_Trader):
    """An agent that lists one item and sells it.

    Attributes:
        item: Chosen at random the first time it acts.
        listing: What is on show now, or soon will be.
    """

    item: AssetName | None = None
    price: Decimal = Decimal(0)
    listing: TransactionId | None = None
    restocked: datetime = START - _WEEK

    def act(self, me: Participant) -> timedelta:
        """Trades for one turn, and returns how long to wait until the next."""
        random = me.random
        item = self.item = self.item or AssetName(random.choice(_ITEMS))
        if me.clock.now - self.restocked >= _WEEK:
            self.restocked = me.clock.now
            me.issue(item, Amount(random.randint(10, 40)))

        for deal in self.finish(me):
            if deal.state != "committed" and deal.transaction == self.listing:
                self.listing = None
        if self.listing is None:
            self.price = Decimal(random.randint(500, 20_000)) / 100
            terms: dict[str, JsonValue] = {
                "description": f"Our {item}, new and boxed.",
                "item": item,
                "unit_price": self._price(),
            }
            self.listing = self.start(me, me.create(Listing.name, terms))
        elif self.listing not in self.started and random.random() < 0.03:
            link = Link(kind=LinkKind.REVERSES, transaction=self.listing)
            self.start(me, me.create(CloseListing.name, {}, link=link))
            self.listing = None

        for deal in self.offers(me):
            self._answer(me, deal)
        self._refund_something(me)
        return timedelta(hours=random.uniform(6, 18))

    def _price(self) -> dict[str, JsonValue]:
        return {"amount": str(Amount(self.price)), "currency": "EUR"}

    def _answer(self, me: Participant, deal: DealView) -> None:
        terms, mood = deal.written_by_parties.terms, me.random.random()
        if mood < 0.05:
            return  # It forgets, and the offer expires.
        fair = (
            "unit_price" not in terms
            or Decimal(terms["unit_price"]["amount"]) >= self.price
        )
        if fair:
            self.accept(me, deal)
        else:
            self.reject(me, deal, terms | {"unit_price": self._price()})

    def _refund_something(self, me: Participant) -> None:
        """Now and then something was broken."""
        if me.random.random() >= 0.05:
            return
        orders = [
            transaction
            for transaction, info in me.records.kept.items()
            if {"unit_price", "quantity"} <= info.content.terms.keys()
        ]
        if not orders:
            return
        order = me.agent.look(me.random.choice(orders))
        if order.state != "committed":
            return
        terms = order.written_by_parties.terms
        price = Amount(terms["unit_price"]["amount"])
        broken = Amount(me.random.randint(1, int(terms["quantity"])))
        wanted: dict[str, JsonValue] = {
            "quantity": str(broken),
            "amount": str(price * broken),
        }
        link = Link(kind=LinkKind.REVERSES, transaction=order.transaction)
        buyer = _member(order, _BUYER)
        self.start(me, me.create(Refund.name, wanted, {_BUYER: buyer}, link))


@dataclass
class _Work:
    transaction: TransactionId
    credits: int
    seller: AgentId
    deadline: datetime


@dataclass
class Buyer(_Trader):
    """An agent that buys from shops and orders work.

    Attributes:
        jobs: Work whose payment is in escrow, or soon will be.
        paid: When its budget was last issued.
    """

    jobs: list[_Work] = field(default_factory=list[_Work])
    paid: datetime = START - _MONTH

    def act(self, me: Participant) -> timedelta:
        """Trades for one turn, and returns how long to wait until the next."""
        random = me.random
        if me.clock.now - self.paid >= _MONTH:
            self.paid = me.clock.now
            me.issue(_BUDGET, Amount(6000))

        for deal in self.finish(me):
            self._after(me, deal)
        for deal in self.offers(me):  # Only refunds.
            self.accept(me, deal)
        if random.random() < 0.3:
            self._shop(me)
        if random.random() < 0.05:
            self._order_work(me)
        for job in list(self.jobs):
            self._pay(me, job)
        return timedelta(hours=random.uniform(6, 18))

    def _after(self, me: Participant, deal: DealView) -> None:
        if deal.state != "committed":
            self.jobs = [
                job for job in self.jobs if job.transaction != deal.transaction
            ]
        better = deal.written_by_parties.suggested_terms
        if better is not None and me.random.random() < 0.7:
            link = Link(kind=LinkKind.REPLACES, transaction=deal.transaction)
            seller = _member(deal, _SELLER)
            self.start(
                me,
                me.create(PurchaseOrder.name, better, {_SELLER: seller}, link),
            )

    def _shop(self, me: Participant) -> None:
        on_show, _ = me.agent.deals("public", [], 0)
        if not on_show:
            return
        listing = me.agent.look(me.random.choice(on_show).transaction)
        terms = dict(listing.written_by_parties.terms)
        del terms["description"]
        price = Decimal(terms["unit_price"]["amount"])
        if me.random.random() < 0.25:
            price = (price * Decimal("0.9")).quantize(Decimal("0.01"))
        terms["unit_price"] = {"amount": str(Amount(price)), "currency": "EUR"}
        terms["quantity"] = str(me.random.randint(1, 12))
        link = Link(kind=LinkKind.FOLLOWS, transaction=listing.transaction)
        seller = _member(listing, _SELLER)
        self.start(
            me, me.create(PurchaseOrder.name, terms, {_SELLER: seller}, link)
        )

    def _order_work(self, me: Participant) -> None:
        seller = me.random.choice(me.agent.agents()).id
        price = me.random.randint(20, 300)
        deadline = me.clock.now + me.random.randint(3, 20) * _DAY
        terms: dict[str, JsonValue] = {
            "task": f"Repair {me.random.randint(1, 9)} machines",
            "credits": str(price),
            "deadline": base.write_time(deadline),
        }
        started = self.start(
            me, me.create(PaidWork.name, terms, {_SELLER: seller})
        )
        if started is not None:
            self.jobs.append(_Work(started, price, seller, deadline))

    def _pay(self, me: Participant, job: _Work) -> None:
        """Most work is confirmed, some of it in two parts.

        The rest is taken back.
        """
        if job.transaction in self.started:
            return
        late = me.clock.now >= job.deadline
        if not late and me.random.random() >= 0.1:
            return
        part = job.credits
        if not late and part > 1 and me.random.random() < 0.3:
            part = me.random.randint(1, part - 1)
        template = ReclaimPayment if late else ReleasePayment
        link = Link(kind=LinkKind.FOLLOWS, transaction=job.transaction)
        deal = me.create(template.name, {"credits": str(part)}, link=link)
        if deal is None or self.start(me, deal) is None:
            return
        accepted = me.attempt(
            lambda: me.agent.commit(deal.transaction, deal.hash, 0)
        )
        del self.started[deal.transaction]
        if accepted is not None and accepted.state == "committed":
            job.credits -= part
            if job.credits == 0:
                self.jobs.remove(job)


def _member(deal: DealView, role: RoleName) -> AgentId:
    return next(party.agent for party in deal.parties if party.role == role)
