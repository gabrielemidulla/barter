"""One purchase order from offer to receipt, in a single process.

Needs no database or network.

uv run python examples/first_order.py

`simulation/memory_exchange.py` plays the exchange here. It applies the same
rules as the real one.
"""

from collections import deque
from datetime import timedelta
import json

from transactor.core.mandates import Limit, Mandate, Period
from transactor.protocol import receipts
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.ids import (
    AgentId,
    AssetName,
    Currency,
    MandateId,
    PrincipalId,
    ServiceName,
    TransactionId,
)
from transactor.protocol.keys import PrivateKey
from transactor.simulation.fake_services import FakeService, Fault
from transactor.simulation.template_check import memory_exchange
from transactor.simulation.template_check.memory_exchange import (
    NOW,
    SALT,
    Agent,
    Exchange,
)
from transactor.templates.purchase_order import OrderTerms, PurchaseOrder

EUR, SENSOR, BUDGET = (
    Currency("EUR"),
    AssetName("sensor"),
    AssetName("budget-eur"),
)


def new_agent(name: str) -> Agent:
    """An agent with its own key.

    Its owner lets it agree to orders of up to 500 euros.
    """
    me, owner = AgentId(f"agt_{name}"), PrincipalId(f"prn_{name}")
    mandate = Mandate(
        id=MandateId(f"mnd_{name}"),
        principal=owner,
        agent=me,
        templates=(PurchaseOrder.name,),
        limits=(
            Limit(asset=EUR, per_deal=Amount("500"), per_period=Amount("2000")),
        ),
        period=Period.MONTH,
        expires_at=NOW + timedelta(days=365),
        salt=SALT,
    )
    return Agent(me, owner, PrivateKey.generate(), mandate)


def trade(
    exchange: Exchange, buyer: Agent, seller: Agent, outside: FakeService
) -> TransactionId:
    """Drafts, signs and commits one order, and returns its id."""
    price = Money(amount=Amount("27"), currency=EUR)
    terms = OrderTerms(item=SENSOR, quantity=Amount("10"), unit_price=price)

    # 1. The buyer drafts the order. The preview is exactly what a commit will
    # do.
    deal = exchange.draft(PurchaseOrder(), terms, buyer, seller)
    preview = exchange.deals[deal].deal.content.preview
    print(
        "The preview that everyone signs:",
        json.dumps(preview, indent=2)[:400],
        "...",
    )

    # 2. Both sign. Nothing is binding yet, and either of them could still
    # withdraw.
    memory_exchange.ok(exchange.propose(deal, buyer))
    memory_exchange.ok(exchange.accept(deal, seller))

    # 3. The buyer commits with one more signature. From here it all happens, or
    # nothing does.
    memory_exchange.ok(exchange.commit(deal, buyer))
    exchange.work(deal, outside)
    return deal


def report(
    exchange: Exchange, deal: TransactionId, outside: FakeService
) -> str:
    """Prints what happened and returns the outcome on the receipt."""
    # 4. Everyone gets a receipt, which anyone can check without asking the
    # exchange.
    signed = exchange.receipts[deal]
    receipt = receipts.verify(signed.token, exchange.key.public)
    calls = [
        f"undo {call.operation}" if call.undo else call.operation
        for call in outside.happened
    ]
    print("Calls to services: ", ", ".join(calls))
    print("The receipt says:  ", receipt.outcome)
    return receipt.outcome


def main(*faults: Fault | None) -> str:
    """`faults` says what goes wrong with each call to a service."""
    exchange = Exchange()
    buyer, seller = (
        exchange.join(new_agent("atlas")),
        exchange.join(new_agent("nova")),
    )
    exchange.give(buyer.principal, buyer.principal, BUDGET, "1000")
    exchange.give(seller.principal, seller.principal, SENSOR, "100")
    outside = FakeService(ServiceName("outside"), faults=deque(faults))

    deal = trade(exchange, buyer, seller, outside)
    outcome = report(exchange, deal, outside)
    left = exchange.available(seller.principal, seller.principal, SENSOR)
    print("The seller still has", left, "sensors")
    return outcome


if __name__ == "__main__":
    print("--- Everything works ---")
    main()
    print(
        "\n--- The payment works, but shipping fails: the payment is taken"
        " back ---"
    )
    main(None, Fault.FAIL)
