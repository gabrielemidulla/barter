"""What agents that follow rules have in common."""

from dataclasses import dataclass, field

from pydantic import JsonValue

from transactor.connector.views.deals import DealView
from transactor.protocol.ids import TransactionId
from transactor.simulation.engine import Participant


@dataclass
class Trader:
    """Finishes the deals it started, and answers the ones it was offered.

    A policy with rules can inherit from it.

    Attributes:
        changes_mind: How likely it backs out of a deal that was accepted.
        started: Its own deals that have not ended yet.
    """

    changes_mind: float = 0.0

    started: dict[TransactionId, None] = field(
        default_factory=dict[TransactionId, None]
    )

    def start(
        self, me: Participant, deal: DealView | None
    ) -> TransactionId | None:
        """Proposes a deal that was just created, and keeps track of it.

        Returns its id, or None if there is no deal.
        """
        if deal is None:
            return None
        self.started[deal.transaction] = None
        me.attempt(lambda: me.agent.propose(deal.transaction, deal.hash))
        return deal.transaction

    def finish(self, me: Participant) -> list[DealView]:
        """Take each started deal one step further.

        Returns those that have ended.
        """
        ended: list[DealView] = []
        for transaction in list(self.started):
            deal = me.agent.look(transaction)
            match deal.state:
                case "draft":  # The owner had to approve it first.
                    me.attempt(
                        lambda deal=deal: me.agent.propose(
                            deal.transaction, deal.hash
                        )
                    )
                case "accepted" if me.random.random() < self.changes_mind:
                    me.attempt(
                        lambda deal=deal: me.agent.back_out(
                            deal.transaction, deal.hash
                        )
                    )
                case "accepted":
                    me.attempt(
                        lambda deal=deal: me.agent.commit(
                            deal.transaction, deal.hash, 0
                        )
                    )
                case "committed" | "cancelled" | "rolled-back":
                    del self.started[transaction]
                    ended.append(deal)
                case "proposed" | "committing" | "stuck":
                    pass
        return ended

    def offers(self, me: Participant) -> list[DealView]:
        """Deals that wait for this agent's answer."""
        found, _ = me.agent.deals("mine", ["proposed"], 0)
        waiting = [
            each.transaction
            for each in found
            if each.transaction not in self.started
        ]
        return [me.agent.look(transaction) for transaction in waiting]

    def accept(self, me: Participant, deal: DealView) -> None:
        """Accepts an offer. A refusal by the exchange is only counted."""
        me.attempt(lambda: me.agent.accept(deal.transaction, deal.hash))

    def reject(
        self,
        me: Participant,
        deal: DealView,
        terms: dict[str, JsonValue] | None,
    ) -> None:
        """Rejects an offer, and may suggest other terms."""
        me.attempt(lambda: me.agent.reject(deal.transaction, deal.hash, terms))
