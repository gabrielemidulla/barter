"""The eight states of a deal.

Each is its own type, so an illegal step does not type-check.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import Field

from transactor.core.deal import Deal
from transactor.protocol.base import Struct
from transactor.protocol.receipts import RecordedSignature

# In the order in which they were recorded.
type Signatures = tuple[RecordedSignature, ...]


class Direction(StrEnum):
    """Whether the calls are being made or taken back."""

    FORWARD = "forward"
    UNDOING = "undoing"


class StepResult(Struct):
    """How one call, or its undo, ended.

    Attributes:
        call: The position of the call in the plan.
        reference: What the outside service calls it, such as a payment ID.
        reason: Why it failed, if the service says so. Left out if empty, so
            older hashes stay the same.
        by_operator: An operator supplied the result.
    """

    call: int
    undo: bool
    done: bool
    reference: str | None = None
    reason: str | None = Field(
        default=None, exclude_if=lambda reason: reason is None
    )
    by_operator: bool = False


@dataclass(frozen=True, slots=True)
class Draft:
    """Drafted, and not signed yet."""

    deal: Deal


@dataclass(frozen=True, slots=True)
class Proposed:
    """Signed by the initiator, and not yet by every party."""

    deal: Deal
    signatures: Signatures


@dataclass(frozen=True, slots=True)
class Accepted:
    """Signed by every party, and not committed yet."""

    deal: Deal
    signatures: Signatures


@dataclass(frozen=True, slots=True)
class Committing:
    """The calls to outside services are running.

    `direction` and `results` tell a new worker exactly where the last one
    stopped.

    Attributes:
        started_at: When the current step was first sent, or None if it never
            was.
    """

    deal: Deal
    signatures: Signatures
    direction: Direction = Direction.FORWARD
    results: tuple[StepResult, ...] = ()
    started_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Stuck:
    """The exchange cannot tell what happened. An operator must find out.

    Attributes:
        settle_from: Until then, a call from a worker that froze could still be
            on its way.
    """

    deal: Deal
    signatures: Signatures
    direction: Direction
    results: tuple[StepResult, ...]
    settle_from: datetime


@dataclass(frozen=True, slots=True)
class Committed:
    """The deal is binding and everything in it has happened."""

    deal: Deal
    signatures: Signatures
    results: tuple[StepResult, ...]
    ended_at: datetime


@dataclass(frozen=True, slots=True)
class Cancelled:
    """The deal ended before it was committed."""

    deal: Deal
    signatures: Signatures
    reason: str
    ended_at: datetime


@dataclass(frozen=True, slots=True)
class RolledBack:
    """A call failed, so everything done was taken back."""

    deal: Deal
    signatures: Signatures
    results: tuple[StepResult, ...]
    ended_at: datetime


# Not yet committed, so it can still be cancelled.
type Open = Draft | Proposed | Accepted
type Ended = Committed | Cancelled | RolledBack
type Transaction = Open | Committing | Stuck | Ended
