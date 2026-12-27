"""The examples in the documentation still work."""

from examples import event_ticket, first_order
from transactor.core.template import has_personal_data
from transactor.simulation.services import Fault
from transactor.simulation.template_kit import problems


def test_the_first_order() -> None:
    assert first_order.main() == "committed"
    assert first_order.main(None, Fault.FAIL) == "rolled-back"


def test_a_template_of_your_own() -> None:
    assert problems(event_ticket.TICKET) == []
    assert has_personal_data(event_ticket.TicketTerms)
