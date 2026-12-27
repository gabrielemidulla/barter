import pytest

from tests import helpers
from tests.helpers import NOW, Agent, Exchange, PurchaseOrder, Refund
from transactor.core import effects as fx
from transactor.core.states import Committed
from transactor.core.template import TemplateError
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import TransactionId


def bought(
    exchange: Exchange, atlas: Agent, nova: Agent, payment: str | None
) -> TransactionId:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    exchange.commit(deal, atlas)
    assert isinstance(
        exchange.run_worker(deal, fx.Done(payment), fx.Done()), Committed
    )
    return deal


def test_the_services_learn_who_pays_and_who_ships(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    charge, ship = exchange.deals[deal].deal.plan.calls
    assert charge.request == {
        "from": "prn_atlas",
        "to": "prn_nova",
        "amount": "1350",
        "currency": "EUR",
    }
    assert ship.request == {
        "from": "prn_nova",
        "to": "prn_atlas",
        "item": "sensor",
        "quantity": "50",
    }


def test_a_refund_names_the_payment(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    link = (LinkKind.REVERSES, bought(exchange, atlas, nova, "pay_1"))
    refund = exchange.draft(
        Refund(), helpers.giving_back("50", "1350"), nova, atlas, link=link
    )
    plan = exchange.deals[refund].deal.plan
    assert [hold.asset.name for hold in plan.holds] == ["budget-eur", "sensor"]
    assert plan.calls[0].request == {
        "payment": "pay_1",
        "amount": "1350",
        "currency": "EUR",
    }
    goods = exchange.draft(
        Refund(), helpers.giving_back("1", "0"), nova, atlas, link=link
    )
    assert exchange.deals[goods].deal.plan.calls == ()


def test_refunds_that_make_no_sense(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    link = (LinkKind.REVERSES, bought(exchange, atlas, nova, None))
    with pytest.raises(TemplateError, match="give something back"):
        exchange.draft(
            Refund(), helpers.giving_back("0", "0"), nova, atlas, link=link
        )
    with pytest.raises(TemplateError, match="by hand"):
        exchange.draft(
            Refund(), helpers.giving_back("0", "1"), nova, atlas, link=link
        )
    assert exchange.now == NOW
