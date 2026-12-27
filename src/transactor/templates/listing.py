"""Offer something to everyone.

A listing is public and binds nobody. A buyer answers it with an order that
follows it, and the seller can still refuse that order. A listing stays open
until its seller closes it.
"""

from collections.abc import Sequence
from datetime import timedelta
from typing import override

from pydantic import Field

from transactor.core.template import Action, Request, Template, Terms
from transactor.protocol.amounts import Money
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import AssetName, RoleName, TemplateName

# The same role as in an order. Nobody else can then be the seller of an order
# that follows.
SELLER = RoleName("seller")


class ListingTerms(Terms):
    """What is on offer, and at what price."""

    description: str = Field(
        min_length=1,
        max_length=500,
        description=(
            "What it is, so that buyers find it who do not know what the seller"
            " calls it."
        ),
    )
    item: AssetName
    """The name of it in the seller's stock. Orders have to use it too."""
    unit_price: Money
    """What the seller asks for one unit."""


class Listing(Template[ListingTerms]):
    """Shows everyone what the seller sells. It binds nobody."""

    name = TemplateName("listing")
    version = 2
    about = (
        "Show everyone what you sell and at what price. It reserves no stock"
        " and binds nobody. The seller creates, proposes and commits it alone,"
        " and only then can others see it. Then it stays, for any length of"
        " time, until the seller closes it with a close-listing. Buyers answer"
        " it with a purchase-order that follows it, and can offer another"
        " price."
    )
    initiator = SELLER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)
    public = True
    reversed_by = TemplateName("close-listing")

    @property
    @override
    def terms(self) -> type[ListingTerms]:
        return ListingTerms

    @override
    def actions(self, request: Request[ListingTerms]) -> Sequence[Action]:
        del request
        return ()


class CloseTerms(Terms):
    """There is nothing to agree on."""


class CloseListing(Template[CloseTerms]):
    """Hides the listing and stops new orders that follow it."""

    name = TemplateName("close-listing")
    version = 2
    about = (
        "Hide a listing, so that nobody can order from it any more. Its seller"
        " does this alone."
    )
    continues = LinkKind.REVERSES
    initiator = SELLER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    @override
    def terms(self) -> type[CloseTerms]:
        return CloseTerms

    @override
    def actions(self, request: Request[CloseTerms]) -> Sequence[Action]:
        del request
        return ()
