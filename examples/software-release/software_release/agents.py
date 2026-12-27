"""Agents that follow simple rules, for simulations."""

from dataclasses import dataclass, field
from datetime import timedelta

from pydantic import JsonValue

from barter.protocol.ids import TransactionId
from barter.simulation.agents.trader import Trader
from barter.simulation.engine import Participant
from software_release.release import OPERATIONS, SECURITY, SoftwareRelease


@dataclass
class Developer(Trader):
    """Proposes a new version one day after the last one has ended.

    Attributes:
        security: The name of the agent it asks to review for security.
    """

    security: str = "security"
    versions: int = 0

    def act(self, me: Participant) -> timedelta:
        """Finishes the last release, or proposes the next."""
        if self.finish(me):
            return timedelta(days=1)
        if not self.started:
            self.versions += 1
            self._release(me)
        return timedelta(hours=1)

    def _release(self, me: Participant) -> None:
        ids = {each.name: each.id for each in me.agent.agents()}
        images = {
            part: f"sha256:{me.random.randbytes(32).hex()}"
            for part in ("api", "website")
        }
        terms: dict[str, JsonValue] = {
            "version": f"1.{self.versions}",
            "changes": "Faster search.",
            "parts": [
                {"name": part, "image": image} for part, image in images.items()
            ],
        }
        reviewers = {
            SECURITY: ids[self.security],
            OPERATIONS: ids["operations"],
        }
        self.start(me, me.create(SoftwareRelease.name, terms, reviewers))


@dataclass
class Reviewer(Trader):
    """Reviews every release once.

    Attributes:
        finds_problem: How likely it rejects one.
    """

    finds_problem: float = 0.0
    reviewed: set[TransactionId] = field(default_factory=set[TransactionId])

    def act(self, me: Participant) -> timedelta:
        """Answers what is waiting."""
        for deal in self.offers(me):
            if deal.transaction in self.reviewed:
                continue
            self.reviewed.add(deal.transaction)
            if me.random.random() < self.finds_problem:
                self.reject(me, deal, None)
            else:
                self.accept(me, deal)
        return timedelta(hours=1)
