"""Swap any assets on the exchange for any others.

This is the most general kind of deal. It needs no outside service, so it
happens at once and completely.
"""

from collections.abc import Sequence
from datetime import timedelta
from typing import override

from pydantic import Field

from transactor.core.template import (
    Account,
    Action,
    Move,
    Request,
    Template,
    TemplateError,
    Terms,
)
from transactor.protocol.amounts import Amount
from transactor.protocol.base import Struct
from transactor.protocol.ids import AssetId, RoleName, TemplateName

PROPOSER, PARTNER = RoleName("proposer"), RoleName("partner")


class Units(Struct):
    """How much of one asset."""

    asset: AssetId = Field(description="As list_balances shows its id.")
    quantity: Amount


class TradeTerms(Terms):
    """What each side gives."""

    proposer_gives: tuple[Units, ...] = Field(max_length=20)
    partner_gives: tuple[Units, ...] = Field(max_length=20)
    """Leave it empty for a gift."""


class Trade(Template[TradeTerms]):
    """Moves units both ways between two owners."""

    name = TemplateName("trade")
    version = 1
    about = (
        "Swap units that are kept on this exchange, such as credits, shares or"
        " tickets, for other units. Both sides get what they were promised at"
        " the same moment. It does not move outside money such as EUR, and"
        " ships nothing. To give something back, make another trade."
    )
    initiator = PROPOSER
    others = (PARTNER,)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    @override
    def terms(self) -> type[TradeTerms]:
        return TradeTerms

    @override
    def actions(self, request: Request[TradeTerms]) -> Sequence[Action]:
        terms = request.terms
        if not (terms.proposer_gives or terms.partner_gives):
            raise TemplateError("one side has to give something")
        return [
            Move(units.asset, units.quantity, Account(giver), Account(taker))
            for giver, taker, given in (
                (PROPOSER, PARTNER, terms.proposer_gives),
                (PARTNER, PROPOSER, terms.partner_gives),
            )
            for units in given
        ]
