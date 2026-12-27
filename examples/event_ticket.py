"""A kind of deal of your own: a ticket with the visitor's name on it.

Try it in every situation, with every step failing, getting lost or staying
unclear:

uv run transactor test-template examples.event_ticket:TICKET

docs/templates.md explains each part.
"""

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Annotated, override

from transactor.core.template import (
    PERSONAL,
    Account,
    Action,
    Asset,
    AtLeast,
    Call,
    Move,
    Request,
    Template,
    Terms,
)
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.ids import (
    AccountName,
    AssetName,
    Currency,
    Name,
    RoleName,
    ServiceName,
    TemplateName,
)
from transactor.simulation.template_check.checker import Example

VISITOR, ORGANISER = RoleName("visitor"), RoleName("organiser")
PAYMENTS, BOX_OFFICE = ServiceName("payments"), ServiceName("box-office")
CHARGE, PRINT = Name("charge"), Name("print")
HOUR = timedelta(hours=1)


class TicketTerms(Terms):
    """What the visitor and the organiser agree on."""

    event: AssetName
    """The organiser issues one unit of it for each seat."""
    price: Money
    """For one seat."""
    # PERSONAL: the exchange erases it once the deal is long over.
    visitor: Annotated[str, PERSONAL]
    """The name on the ticket."""


class EventTicket(Template[TicketTerms]):
    """A deal that sells one seat and prints the ticket."""

    name = TemplateName("event-ticket")
    version = 1
    about = (
        "Buy one seat at an event. The visitor creates it and is charged at the"
        " commit. Then the ticket is printed with the visitor's name, and"
        " cannot be given back."
    )
    initiator = VISITOR
    others = (ORGANISER,)
    services = (PAYMENTS, BOX_OFFICE)
    expires_after = timedelta(minutes=15)
    expires_at_most = timedelta(hours=1)

    @property
    @override
    def terms(self) -> type[TicketTerms]:
        return TicketTerms

    @override
    def commitments(
        self, request: Request[TicketTerms]
    ) -> Mapping[RoleName, Sequence[Money]]:
        """What counts against the limits that each owner has set."""
        return {
            VISITOR: [request.terms.price],
            ORGANISER: [request.terms.price],
        }

    @override
    def conditions(self, request: Request[TicketTerms]) -> Sequence[AtLeast]:
        """Lets the organiser's agent see at once that a seat is free."""
        return [
            AtLeast(
                ORGANISER, Asset(ORGANISER, request.terms.event), Amount("1")
            )
        ]

    @override
    def actions(self, request: Request[TicketTerms]) -> Sequence[Action]:
        """In this order.

        If one fails, the earlier ones are undone. The last cannot be undone.
        """
        terms = request.terms
        seat = Asset(ORGANISER, terms.event)
        return [
            Move(
                seat,
                Amount("1"),
                Account(ORGANISER),
                Account(VISITOR, AccountName("tickets")),
            ),
            Call(
                service=PAYMENTS,
                operation=CHARGE,
                request={
                    "from": request.parties[VISITOR].principal,
                    "to": request.parties[ORGANISER].principal,
                    "amount": str(terms.price.amount),
                    "currency": terms.price.currency,
                },
                amounts=[terms.price],
                wait_at_most=HOUR,
            ),
            Call(
                service=BOX_OFFICE,
                operation=PRINT,
                request={"event": terms.event, "visitor": terms.visitor},
                amounts=[],
                wait_at_most=HOUR,
                final=True,
            ),
        ]


TICKET = Example(
    EventTicket(),
    TicketTerms(
        event=AssetName("concert"),
        price=Money(amount=Amount("45"), currency=Currency("EUR")),
        visitor="Ada Example",
    ),
    moves_nothing=(PRINT,),
)
