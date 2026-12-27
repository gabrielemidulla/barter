"""Pay for work that is delivered later.

The credits wait in escrow. When the work is done, the buyer confirms it and the seller is paid.
After the deadline, the buyer can take back what is left. The seller has no say in either, so this
protects only the buyer. If the seller needs protection too, write a template with a third role
that can also release the credits.

A mandate limits currencies, not credits. An agent that may use this template can put all of its
owner's credits in escrow.
"""

from collections.abc import Sequence
from datetime import timedelta

from pydantic import Field

from transactor.core.template import (
    OPERATOR,
    Account,
    Asset,
    Effect,
    Escrow,
    Hold,
    OriginalEscrow,
    Request,
    Template,
    Terms,
    Unlock,
)
from transactor.protocol.amounts import Amount
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import AssetName, RoleName, TemplateName
from transactor.protocol.struct import Timestamp

BUYER, SELLER = RoleName("buyer"), RoleName("seller")
CREDITS = Asset(OPERATOR, AssetName("credits"))


class WorkTerms(Terms):
    task: str = Field(min_length=1, max_length=2000)
    credits: Amount
    deadline: Timestamp
    """From then on, the buyer can take back credits that it has not released."""


class PaidWork(Template[WorkTerms]):
    name = TemplateName("paid-work")
    version = 1
    initiator = BUYER
    others = (SELLER,)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    def terms(self) -> type[WorkTerms]:
        return WorkTerms

    def effects(self, request: Request[WorkTerms]) -> Sequence[Effect]:
        escrow = Escrow(
            rules=(
                Unlock((BUYER,), to=SELLER),
                Unlock((BUYER,), to=BUYER, not_before=request.terms.deadline),
            )
        )
        return [Hold(CREDITS, request.terms.credits, Account(BUYER), to=escrow)]


class PaymentTerms(Terms):
    credits: Amount
    """All that is left in escrow, or a part of it."""


class ReleasePayment(Template[PaymentTerms]):
    """The buyer confirms the work, or a part of it, and the seller is paid."""

    name = TemplateName("release-payment")
    version = 1
    continues = LinkKind.FOLLOWS
    initiator = BUYER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    def terms(self) -> type[PaymentTerms]:
        return PaymentTerms

    def effects(self, request: Request[PaymentTerms]) -> Sequence[Effect]:
        return [Hold(CREDITS, request.terms.credits, OriginalEscrow(), to=Account(SELLER))]


class ReclaimPayment(ReleasePayment):
    """The deadline has passed, and the buyer takes back what it did not release."""

    name = TemplateName("reclaim-payment")

    def effects(self, request: Request[PaymentTerms]) -> Sequence[Effect]:
        return [Hold(CREDITS, request.terms.credits, OriginalEscrow(), to=Account(BUYER))]
