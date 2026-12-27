"""Tries the deal in every situation that it can get into."""

from ticket_shop.event_ticket import PRINT, EventTicket, TicketTerms

from transactor.simulation.template_check import checker
from transactor.simulation.template_check.checker import Example
from transactor.templates import Amount, AssetName, Currency, Money

TICKET = Example(
    EventTicket(),
    TicketTerms(
        event=AssetName("concert"),
        price=Money(amount=Amount("45"), currency=Currency("EUR")),
        visitor="Ada Example",
    ),
    moves_nothing=(PRINT,),
)


def test_it_always_ends_completely_or_not_at_all() -> None:
    assert checker.problems(TICKET) == []
