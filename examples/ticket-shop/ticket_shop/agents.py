"""Two agents that follow simple rules, for simulations."""

from dataclasses import dataclass
from datetime import timedelta

from pydantic import JsonValue

from ticket_shop.event_ticket import ORGANISER, EventTicket
from transactor.simulation.agents.trader import Trader
from transactor.simulation.engine import Participant


@dataclass
class Organiser(Trader):
    """Accepts every order at or above its price."""

    price: int = 45

    def act(self, me: Participant) -> timedelta:
        """Answers what is waiting."""
        for deal in self.offers(me):
            terms = deal.written_by_parties.terms
            if float(terms["price"]["amount"]) >= self.price:
                self.accept(me, deal)
            else:
                self.reject(me, deal, None)
        return timedelta(minutes=5)


@dataclass
class Visitor(Trader):
    """Tries to buy one ticket."""

    offer: int = 45
    asked: bool = False

    def act(self, me: Participant) -> timedelta:
        """Orders once, and commits when the organiser has accepted."""
        self.finish(me)
        if not self.asked:
            self.asked = True
            [organiser] = [
                each.id for each in me.agent.agents() if each.name == "hall"
            ]
            terms: dict[str, JsonValue] = {
                "event": "concert",
                "price": {"amount": str(self.offer), "currency": "EUR"},
                "visitor": me.name,
            }
            self.start(
                me, me.create(EventTicket.name, terms, {ORGANISER: organiser})
            )
        return timedelta(minutes=2)
