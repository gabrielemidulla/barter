"""Pay for work that is delivered later.

The credits wait in escrow. When the work is done, the buyer confirms it and the
seller is paid. After the deadline, the buyer can take back what is left. The
seller has no say in either, so this protects only the buyer. If the seller
needs protection too, write a template with a third role that can also release
the credits.

A mandate limits currencies, not credits. An agent that may use this template
can put all of its owner's credits in escrow.
"""

from collections.abc import Sequence
from datetime import timedelta
from typing import override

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
from transactor.protocol.base import AnyTimestamp
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import AssetName, RoleName, TemplateName

BUYER, SELLER = RoleName("buyer"), RoleName("seller")
CREDITS = Asset(OPERATOR, AssetName("credits"))


class WorkTerms(Terms):
    """The work, its price and its deadline."""

    task: str = Field(min_length=1, max_length=2000)
    """What to do, with everything that counts.

    Messages to the seller are not part of the deal.
    """
    credits: Amount
    """The price of all the work."""
    deadline: AnyTimestamp
    """From then on, the buyer can take back what it did not release."""


class PaidWork(Template[WorkTerms]):
    """Puts the buyer's credits in escrow until the work is done."""

    name = TemplateName("paid-work")
    version = 2
    about = (
        "Pay credits for work that is delivered later. The buyer creates it. At"
        " the commit, the credits go into escrow, where neither side can spend"
        " them. The buyer pays the seller from there with one or more"
        " release-payment deals. After the deadline, it can take back the rest"
        " with a reclaim-payment. Nothing is released by itself, and the seller"
        " cannot force a payment. The exchange does not see whether work was"
        " delivered."
    )
    initiator = BUYER
    others = (SELLER,)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    @override
    def terms(self) -> type[WorkTerms]:
        return WorkTerms

    @override
    def effects(self, request: Request[WorkTerms]) -> Sequence[Effect]:
        escrow = Escrow(
            rules=(
                Unlock((BUYER,), to=SELLER),
                Unlock((BUYER,), to=BUYER, not_before=request.terms.deadline),
            )
        )
        return [Hold(CREDITS, request.terms.credits, Account(BUYER), to=escrow)]


class PaymentTerms(Terms):
    """The credits to take out of escrow."""

    credits: Amount
    """How much of what is left in escrow: all of it, or a part."""


class ReleasePayment(Template[PaymentTerms]):
    """The buyer confirms the work, or a part of it, and the seller is paid."""

    name = TemplateName("release-payment")
    version = 2
    about = (
        "Pay the seller of a paid-work deal, for all of the work or a part of"
        " it. The credits come from that deal's escrow. The buyer does this"
        " alone, and cannot get them back."
    )
    continues = LinkKind.FOLLOWS
    initiator = BUYER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    @override
    def terms(self) -> type[PaymentTerms]:
        return PaymentTerms

    @override
    def effects(self, request: Request[PaymentTerms]) -> Sequence[Effect]:
        return [
            Hold(
                CREDITS,
                request.terms.credits,
                OriginalEscrow(),
                to=Account(SELLER),
            )
        ]


class ReclaimPayment(ReleasePayment):
    """After the deadline, the buyer takes back what it did not release."""

    name = TemplateName("reclaim-payment")
    about = (
        "Take credits back from the escrow of a paid-work deal, once its"
        " deadline has passed. The buyer does this alone."
    )

    @override
    def effects(self, request: Request[PaymentTerms]) -> Sequence[Effect]:
        return [
            Hold(
                CREDITS,
                request.terms.credits,
                OriginalEscrow(),
                to=Account(BUYER),
            )
        ]
