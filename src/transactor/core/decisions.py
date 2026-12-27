"""What the core can answer.

The server saves a Decision in one database write.
"""

from dataclasses import dataclass, field
from enum import StrEnum

from transactor.core.ledger import Change
from transactor.core.states import Cancelled


class Problem(StrEnum):
    """Why something was refused or cancelled.

    It never says whose condition failed, or why.
    """

    NOT_A_PARTY = "not-a-party"
    NOT_YOUR_TURN = "not-your-turn"
    WRONG_STATE = "wrong-state"
    WRONG_SIGNATURE = "wrong-signature"
    KEY_REVOKED = "key-revoked"
    EXPIRED = "expired"
    TEMPLATE_DISABLED = "template-disabled"
    MANDATE = "mandate-does-not-allow-it"
    CONDITION = "condition-not-met"
    LINK = "linked-deal-does-not-allow-it"
    NOT_ENOUGH = "not-enough-units"
    NOT_ALLOWED = "not-allowed"
    TOO_EARLY = "too-early"
    NOT_REACHABLE = "not-reachable"


@dataclass(frozen=True, slots=True)
class Decision[S]:
    """The request succeeded. This is what to save.

    Attributes:
        state: The new state of the deal.
        ledger: The changes to the ledger.
        start_worker: A worker has to make the next call to an outside service.
        replaced: The older offer that this one cancels.
    """

    state: S
    ledger: tuple[Change, ...] = ()
    start_worker: bool = False
    replaced: Cancelled | None = None


@dataclass(frozen=True, slots=True)
class Refused:
    """The request failed and the deal stays as it was.

    Attributes:
        problem: Why it failed.
        detail: More for the agent that asked. It must not say anything about
            another party.
    """

    problem: Problem
    detail: str | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class WaitsForApproval:
    """The principal must approve this exact envelope.

    Then the agent repeats its request.
    """
