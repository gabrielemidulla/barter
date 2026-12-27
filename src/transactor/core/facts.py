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

# Something that a deal can move.
type Thing = AssetId | Currency


@dataclass(frozen=True, slots=True)
class PartyFacts:
    """What a decision needs to know about one party.

    Attributes:
        key: The agent's active key, or None if it was revoked. A key belongs to
            one agent forever.
        mandate: The agent's active mandate.
        used: The total this agent committed in the other deals it has signed,
            in one period. The period is that of its first signature on this
            deal, or the current one if it has not signed yet. Open proposals
            count. Left out are deals that were cancelled or rolled back, this
            deal, and an open offer that this deal is about to replace.
        approved: The principal has approved this exact envelope.
    """

    key: PublicKey | None
    mandate: Mandate | None
    used: Mapping[Currency, Amount] = field(
        default_factory=dict[Currency, Amount]
    )
    approved: bool = False


@dataclass(frozen=True, slots=True)
class LinkedFacts:
    """The deal that this one replaces, follows or reverses.

    Attributes:
        transaction: That deal, in its current state.
        returned: What other reversals return, including those still committing
            or stuck.
        reversals: How many other reversals there are, counted the same way.
        replaced_by: The deal that was proposed to replace it, whatever became
            of that deal. Drafts do not count. Revising an offer again replaces
            the newest one, so this never changes.
    """

    transaction: Transaction
    returned: Mapping[Thing, Amount] = field(
        default_factory=dict[Thing, Amount]
    )
    reversals: int = 0
    replaced_by: TransactionId | None = None


@dataclass(frozen=True, slots=True)
class Facts:
    """Everything a decision depends on.

    Attributes:
        parties: The facts of each party, by agent.
        ledger: The accounts that the decision needs.
        linked: The deal that the link names, if there is one.
    """

    now: datetime
    parties: Mapping[AgentId, PartyFacts]
    ledger: Ledger
    template_enabled: bool = True
    linked: LinkedFacts | None = None
