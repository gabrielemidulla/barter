"""What an owner can change, and the link to confirm it.

The link opens the exchange's page.

A link only proposes a change. The owner logs in at the exchange, sees there
what would happen, and confirms it or not. So anyone can create a link, even the
agent itself.
"""

import base64
import binascii
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from transactor.protocol import canonical
from transactor.protocol.api import (
    ApproveTransaction,
    ChangeAsset,
    JoinCode,
    Label,
)
from transactor.protocol.base import Struct
from transactor.protocol.ids import AgentId
from transactor.protocol.keys import PublicKey, Token

# It has to fit into a cookie.
LONGEST = 3000


class AddAgent(Struct):
    """Add an agent that has asked to join.

    Attributes:
        code: The join code that the agent's side shows.
        listed: Other agents can find it by name.
    """

    kind: Literal["add-agent"] = "add-agent"
    code: JoinCode
    name: Label
    listed: bool = False


class GiveMandate(Struct):
    """Give an agent a mandate.

    The exchange adds the mandate's ID, agent, principal and random value.
    """

    kind: Literal["give-mandate"] = "give-mandate"
    agent: AgentId
    mandate: dict[str, JsonValue]


class Revoke(Struct):
    """Take away an agent's key or its mandate."""

    kind: Literal["revoke"] = "revoke"
    agent: AgentId
    item: Literal["key", "mandate"]


class ReplaceLostKey(Struct):
    """Give an agent a new key when the old one cannot sign any more.

    Attributes:
        proof: A key claim signed by the new key.
    """

    kind: Literal["replace-lost-key"] = "replace-lost-key"
    agent: AgentId
    key: PublicKey
    proof: Token


class ReviewDeals(Struct):
    """Shows every deal that waits for the owner, each with its own button."""

    kind: Literal["review-deals"] = "review-deals"


class ApproveDeal(Struct):
    """Approve one deal that waits for the owner."""

    kind: Literal["approve-deal"] = "approve-deal"
    deal: ApproveTransaction


class ChangeUnits(Struct):
    """Issue or remove units."""

    kind: Literal["change-units"] = "change-units"
    units: ChangeAsset


class AddStockSystem(Struct):
    """A login that can change this owner's units and nothing else."""

    kind: Literal["add-stock-system"] = "add-stock-system"
    code: JoinCode


class RemoveStockSystem(Struct):
    """Remove the login of a stock system."""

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
    """The link that asks the owner to confirm this change.

    Raises:
        ValueError: The change is too long for a link.
    """
    text = (
        base64.urlsafe_b64encode(canonical.canonical_json(change))
        .rstrip(b"=")
        .decode()
    )
    if len(text) > LONGEST:
        raise ValueError("this change is too long for a link")
    return f"{exchange_url.rstrip('/')}/confirm?change={text}"


def read_change(text: str) -> Change:
    """Read the change out of a link.

    Raises:
        ValueError: The text does not come from a link made by `confirm_link`.
    """
    if len(text) > LONGEST:
        raise ValueError("the change is too long")
    try:
        data = base64.b64decode(
            text + "=" * (-len(text) % 4), altchars=b"-_", validate=True
        )
        return _CHANGE.validate_json(data)
    except (binascii.Error, ValidationError, ValueError) as error:
        raise ValueError("the change is not valid") from error
