"""What an owner can change, and the link that opens the exchange's page to confirm it.

A link only proposes a change. The owner logs in at the exchange, sees there what would happen,
and confirms it or not. So anyone can create a link, even the agent itself.
"""

import base64
import binascii
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from transactor.protocol.api import (
    ApproveTransaction,
    ChangeAsset,
    JoinCode,
    Label,
)
from transactor.protocol.canonical import canonical_json
from transactor.protocol.ids import AgentId
from transactor.protocol.keys import PublicKey, Token
from transactor.protocol.struct import Struct

LONGEST = 3000
"""It has to fit into a cookie."""


class AddAgent(Struct):
    kind: Literal["add-agent"] = "add-agent"
    code: JoinCode
    name: Label
    listed: bool = False
    """Other agents can find it by name."""


class GiveMandate(Struct):
    """The exchange adds the mandate's ID, agent, principal and random value."""

    kind: Literal["give-mandate"] = "give-mandate"
    agent: AgentId
    mandate: dict[str, JsonValue]


class Revoke(Struct):
    kind: Literal["revoke"] = "revoke"
    agent: AgentId
    item: Literal["key", "mandate"]


class ReplaceLostKey(Struct):
    kind: Literal["replace-lost-key"] = "replace-lost-key"
    agent: AgentId
    key: PublicKey
    proof: Token


class ReviewDeals(Struct):
    """Shows every deal that waits for the owner, each with its own button."""

    kind: Literal["review-deals"] = "review-deals"


class ApproveDeal(Struct):
    kind: Literal["approve-deal"] = "approve-deal"
    deal: ApproveTransaction


class ChangeUnits(Struct):
    kind: Literal["change-units"] = "change-units"
    units: ChangeAsset


class AddStockSystem(Struct):
    """A login that can change this owner's units and nothing else."""

    kind: Literal["add-stock-system"] = "add-stock-system"
    code: JoinCode


class RemoveStockSystem(Struct):
    kind: Literal["remove-stock-system"] = "remove-stock-system"
    login: Label


type Change = Annotated[
    AddAgent
    | GiveMandate
    | Revoke
    | ReplaceLostKey
    | ReviewDeals
    | ApproveDeal
    | ChangeUnits
    | AddStockSystem
    | RemoveStockSystem,
    Field(discriminator="kind"),
]

_CHANGE: TypeAdapter[Change] = TypeAdapter(Change)


def confirm_link(exchange_url: str, change: Change) -> str:
    text = base64.urlsafe_b64encode(canonical_json(change)).rstrip(b"=").decode()
    if len(text) > LONGEST:
        raise ValueError("this change is too long for a link")
    return f"{exchange_url.rstrip('/')}/confirm?change={text}"


def read_change(text: str) -> Change:
    """Raises ValueError unless the text comes from a link like the ones above."""
    if len(text) > LONGEST:
        raise ValueError("the change is too long")
    try:
        data = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
        return _CHANGE.validate_json(data)
    except (binascii.Error, ValidationError, ValueError) as error:
        raise ValueError("the change is not valid") from error
