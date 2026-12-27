"""Offer something to everyone.

A listing is public and binds nobody. A buyer answers it with an order that follows it, and the
seller can still refuse that order. A listing stays open until its seller closes it.
"""

from collections.abc import Sequence
from datetime import timedelta

from transactor.core.template import Effect, Request, Template, Terms
from transactor.protocol.amounts import Money
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import AssetName, RoleName, TemplateName

# The same role as in an order. Nobody else can then be the seller of an order that follows.
SELLER = RoleName("seller")


class ListingTerms(Terms):
    item: AssetName
    """What the seller calls it in its stock."""
    unit_price: Money


class Listing(Template[ListingTerms]):
    name = TemplateName("listing")
    version = 1
    initiator = SELLER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)
    public = True
    reversed_by = TemplateName("close-listing")

    @property
    def terms(self) -> type[ListingTerms]:
        return ListingTerms

    def effects(self, request: Request[ListingTerms]) -> Sequence[Effect]:
        del request
        return ()


class CloseTerms(Terms):
    """There is nothing to agree on."""


class CloseListing(Template[CloseTerms]):
    """Hides the listing and stops new orders that follow it."""

    name = TemplateName("close-listing")
    version = 1
    continues = LinkKind.REVERSES
    initiator = SELLER
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    def terms(self) -> type[CloseTerms]:
        return CloseTerms

    def effects(self, request: Request[CloseTerms]) -> Sequence[Effect]:
        del request
        return ()
