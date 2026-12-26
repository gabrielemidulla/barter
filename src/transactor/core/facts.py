"""What a decision depends on. The server locks all of it, then loads it."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from transactor.core.ledger import AssetId, Ledger
from transactor.core.mandates import Mandate
from transactor.core.states import Transaction
from transactor.protocol.amounts import Amount
from transactor.protocol.ids import AgentId, Currency, TransactionId
from transactor.protocol.keys import PublicKey

type Thing = AssetId | Currency


@dataclass(frozen=True, slots=True)
class PartyFacts:
    key: PublicKey | None
    """The agent's active key, or None if it was revoked. A key belongs to one agent forever."""
    mandate: Mandate | None
    """The agent's active mandate."""
    used: Mapping[Currency, Amount] = field(default_factory=dict[Currency, Amount])
    """The total this agent committed in the other deals it has signed, in one period.

    The period is that of its first signature on this deal, or the current one if it has not
    signed yet. Open proposals count. Left out are deals that were cancelled or rolled back,
    this deal, and an open offer that this deal is about to replace."""
    approved: bool = False
    """The principal has approved this exact envelope."""


@dataclass(frozen=True, slots=True)
class LinkedFacts:
    """The deal that this one replaces, follows or reverses."""

    transaction: Transaction
    returned: Mapping[Thing, Amount] = field(default_factory=dict[Thing, Amount])
    """What other reversals return, including those still committing or stuck."""
    reversals: int = 0
    """How many other reversals there are, counted the same way."""
    replaced_by: TransactionId | None = None
    """The deal that was proposed to replace it, whatever became of that deal. Drafts do not
    count. Revising an offer again replaces the newest one, so this never changes."""


@dataclass(frozen=True, slots=True)
class Facts:
    now: datetime
    parties: Mapping[AgentId, PartyFacts]
    ledger: Ledger
    template_enabled: bool = True
    linked: LinkedFacts | None = None
