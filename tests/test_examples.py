"""The examples in the documentation still work."""

from examples import event_ticket, first_order
from transactor.core import template
from transactor.simulation import template_checker
from transactor.simulation.fake_services import Fault


def test_the_first_order() -> None:
    assert first_order.main() == "committed"
    assert first_order.main(None, Fault.FAIL) == "rolled-back"


def test_a_template_of_your_own() -> None:
    assert template_checker.problems(event_ticket.TICKET) == []
    assert template.has_personal_data(event_ticket.TicketTerms)
