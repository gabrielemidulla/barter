"""The examples in the documentation still work."""

from ticket_shop.event_ticket import TicketTerms

from examples import first_order
from transactor.core import template
from transactor.simulation.fake_services import Fault


def test_the_first_order() -> None:
    assert first_order.main() == "committed"
    assert first_order.main(None, Fault.FAIL) == "rolled-back"


def test_personal_data_in_the_ticket_shop() -> None:
    assert template.has_personal_data(TicketTerms)
