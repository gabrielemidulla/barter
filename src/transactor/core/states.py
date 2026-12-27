"""The eight states of a deal. Each is its own type, so an illegal step does not type-check."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import Field

from transactor.core.deal import Deal
from transactor.protocol.receipts import RecordedSignature
from transactor.protocol.struct import Struct

type Signatures = tuple[RecordedSignature, ...]


class Direction(StrEnum):
    FORWARD = "forward"
    UNDOING = "undoing"


class StepResult(Struct):
    """How one call, or its undo, ended."""

    call: int
    """The position of the call in the plan."""
    undo: bool
    done: bool
    reference: str | None = None
    """What the outside service calls it, such as a payment ID."""
    reason: str | None = Field(default=None, exclude_if=lambda reason: reason is None)
    """Why it failed, if the service says so. Left out if empty, so older hashes stay the same."""
    by_operator: bool = False


@dataclass(frozen=True, slots=True)
class Draft:
    deal: Deal


@dataclass(frozen=True, slots=True)
class Proposed:
    deal: Deal
    signatures: Signatures


@dataclass(frozen=True, slots=True)
class Accepted:
    deal: Deal
    signatures: Signatures


@dataclass(frozen=True, slots=True)
class Committing:
    """`direction` and `results` tell a new worker exactly where the last one stopped."""

    deal: Deal
    signatures: Signatures
    direction: Direction = Direction.FORWARD
    results: tuple[StepResult, ...] = ()
    started_at: datetime | None = None
    """When the current step was first sent, or None if it never was."""


@dataclass(frozen=True, slots=True)
class Stuck:
    """The exchange cannot tell what happened. An operator must find out."""

    deal: Deal
    signatures: Signatures
    direction: Direction
    results: tuple[StepResult, ...]
    settle_from: datetime
    """Until then, a call from a worker that froze could still be on its way."""


@dataclass(frozen=True, slots=True)
class Committed:
    deal: Deal
    signatures: Signatures
    results: tuple[StepResult, ...]
    ended_at: datetime


@dataclass(frozen=True, slots=True)
class Cancelled:
    deal: Deal
    signatures: Signatures
    reason: str
    ended_at: datetime


@dataclass(frozen=True, slots=True)
class RolledBack:
    deal: Deal
    signatures: Signatures
    results: tuple[StepResult, ...]
    ended_at: datetime


type Open = Draft | Proposed | Accepted
type Ended = Committed | Cancelled | RolledBack
type Transaction = Open | Committing | Stuck | Ended
