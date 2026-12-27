"""Bart sells his soul to Milhouse for five euros, and gets it back twice.

One purchase order from offer to receipt, in a single process. It needs no
database or network.

uv run python examples/bart_sells_his_soul.py

`simulation/template_check/memory_exchange.py` plays the exchange here. It
applies the same rules as the real one.
"""

from collections import deque
from datetime import timedelta
import json

from barter.core.mandates import Limit, Mandate, Period
from barter.protocol import receipts
from barter.protocol.amounts import Amount, Money
from barter.protocol.ids import (
    AgentId,
    AssetName,
    Currency,
    MandateId,
    PrincipalId,
    ServiceName,
    TransactionId,
)
from barter.protocol.keys import PrivateKey
from barter.simulation.fake_services import FakeService, Fault
from barter.simulation.template_check import memory_exchange
from barter.simulation.template_check.memory_exchange import (
    NOW,
    SALT,
    Agent,
    Exchange,
)
from barter.templates.purchase_order import OrderTerms, PurchaseOrder

EUR, SOUL, BUDGET = (
    Currency("EUR"),
    AssetName("soul"),
    AssetName("budget-eur"),
)


def new_agent(name: str) -> Agent:
    """An agent with its own key.

    Its owner lets it agree to orders of up to 10 euros.
    """
    me, owner = AgentId(f"agt_{name}"), PrincipalId(f"prn_{name}")
    mandate = Mandate(
        id=MandateId(f"mnd_{name}"),
        principal=owner,
        agent=me,
        templates=(PurchaseOrder.name,),
        limits=(
            Limit(asset=EUR, per_deal=Amount("10"), per_period=Amount("20")),
        ),
        period=Period.MONTH,
        expires_at=NOW + timedelta(days=365),
        salt=SALT,
    )
    return Agent(me, owner, PrivateKey.generate(), mandate)


def agree(exchange: Exchange, milhouse: Agent, bart: Agent) -> TransactionId:
    """Drafts the order and gets it signed by both. Returns its id."""
    price = Money(amount=Amount("5"), currency=EUR)
    terms = OrderTerms(item=SOUL, quantity=Amount("1"), unit_price=price)

    # 1. The buyer drafts the order. The preview is exactly what a commit will
    # do.
    deal = exchange.draft(PurchaseOrder(), terms, milhouse, bart)
    preview = exchange.deals[deal].deal.content.preview
    print("Both sign:   ", json.dumps(preview)[:60], "...")

    # 2. Both sign. Nothing is binding yet, and either of them could still
    # withdraw.
    memory_exchange.ok(exchange.propose(deal, milhouse))
    memory_exchange.ok(exchange.accept(deal, bart))
    return deal


def main(*faults: Fault | None, bart_regrets_it: bool = False) -> str:
    """Runs the whole deal and returns how it ended.

    Args:
        faults: What goes wrong with each call to a service.
        bart_regrets_it: He withdraws before Milhouse commits.
    """
    exchange = Exchange()
    milhouse = exchange.join(new_agent("milhouse"))
    bart = exchange.join(new_agent("bart"))
    exchange.give(milhouse.principal, milhouse.principal, BUDGET, "20")
    exchange.give(bart.principal, bart.principal, SOUL, "1")
    outside = FakeService(ServiceName("outside"), faults=deque(faults))

    deal = agree(exchange, milhouse, bart)
    if bart_regrets_it:
        memory_exchange.ok(exchange.withdraw(deal, bart))
    else:
        # 3. The buyer commits with one more signature. From here it all
        # happens, or nothing does.
        memory_exchange.ok(exchange.commit(deal, milhouse))
        exchange.work(deal, outside)

    # 4. Everyone gets a receipt, which anyone can check without asking the
    # exchange.
    token = exchange.receipts[deal].token
    receipt = receipts.verify(token, exchange.key.public)
    calls = [
        f"undo {call.operation}" if call.undo else call.operation
        for call in outside.happened
    ]
    left = exchange.available(bart.principal, bart.principal, SOUL)
    print("Services did:", ", ".join(calls) or "nothing")
    print("Receipt says:", receipt.outcome)
    print("Bart has:    ", "his soul" if left else "five euros and no soul")
    return receipt.outcome


if __name__ == "__main__":
    print("--- Bart has second thoughts before the commit ---")
    main(bart_regrets_it=True)
    print("\n--- Milhouse pays, but the soul cannot be shipped ---")
    main(None, Fault.FAIL)
    print("\n--- Everything works, sadly ---")
    main()
