"""The examples in the documentation still work."""

from examples import event_ticket, first_order
from transactor.core import template
from transactor.simulation.fake_services import Fault
from transactor.simulation.template_check import checker


def test_the_first_order() -> None:
    assert first_order.main() == "committed"
    assert first_order.main(None, Fault.FAIL) == "rolled-back"


def test_a_template_of_your_own() -> None:
    assert checker.problems(event_ticket.TICKET) == []
    assert template.has_personal_data(event_ticket.TicketTerms)
