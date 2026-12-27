"""The examples in the documentation still work."""

from ticket_shop.event_ticket import TicketTerms

from barter.core import template
from barter.simulation.fake_services import Fault
from examples import bart_sells_his_soul


def test_bart_sells_his_soul() -> None:
    assert bart_sells_his_soul.main(bart_regrets_it=True) == "cancelled"
    assert bart_sells_his_soul.main(None, Fault.FAIL) == "rolled-back"
    assert bart_sells_his_soul.main() == "committed"


def test_personal_data_in_the_ticket_shop() -> None:
    assert template.has_personal_data(TicketTerms)
