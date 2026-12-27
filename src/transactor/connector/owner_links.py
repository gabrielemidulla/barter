"""Links for changes that only an owner can make.

Creating one needs no login and no key.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
import time
from typing import Literal

from pydantic import JsonValue, ValidationError

from transactor.connector import login
from transactor.connector.errors import ConnectorError
from transactor.protocol import base, changes, ids
from transactor.protocol.amounts import Amount
from transactor.protocol.api import ChangeAsset, RequestId
from transactor.protocol.changes import Change, ChangeUnits, GiveMandate
from transactor.protocol.ids import (
    AccountName,
    AgentId,
    AssetName,
    PrincipalId,
    TemplateName,
)

_WITH_APPROVAL = 4


def link(exchange_url: str, change: Change) -> str:
    """The link that the owner opens to make this change."""
    return changes.confirm_link(login.check_address(exchange_url), change)


def mandate(
    agent: AgentId,
    *,
    templates: Sequence[str],
    limits: Sequence[str],
    period: Literal["day", "week", "month"],
    days: int,
    counterparties: Sequence[str],
) -> GiveMandate:
    """Without counterparties, the agent may deal with anyone."""
    until = datetime.now(UTC) + timedelta(days=days)
    body = mandate_body(templates, limits, period, until)
    if counterparties:
        body["counterparties"] = [PrincipalId(each) for each in counterparties]
    return GiveMandate(agent=agent, mandate=body)


def mandate_body(
    templates: Sequence[str],
    limits: Sequence[str],
    period: str,
    expires_at: datetime,
) -> dict[str, JsonValue]:
    """A mandate from limits such as EUR:500:2000.

    Raises:
        ConnectorError: A limit is written in another way.
    """
    return {
        "templates": [TemplateName(name) for name in templates],
        "limits": [_limit(text) for text in limits],
        "period": period,
        "expires_at": base.write_time(expires_at),
    }


def _limit(text: str) -> dict[str, JsonValue]:
    parts = text.split(":")
    if not _WITH_APPROVAL - 1 <= len(parts) <= _WITH_APPROVAL:
        raise ConnectorError(
            f"'{text}' is not a limit. Write ASSET:PER_DEAL:PER_PERIOD, such"
            " as EUR:500:2000, and add a fourth part to be asked above an"
            " amount."
        )
    limit: dict[str, JsonValue] = {
        "asset": ids.read_asset(parts[0]),
        "per_deal": str(Amount.parse(parts[1])),
        "per_period": str(Amount.parse(parts[2])),
    }
    if len(parts) == _WITH_APPROVAL:
        limit["approval_above"] = str(Amount.parse(parts[3]))
    return limit


def units(
    change: Literal["issue", "remove"],
    asset: str,
    quantity: str,
    account: str,
    owner: str | None,
) -> ChangeUnits:
    """A change that adds or removes units.

    Raises:
        ConnectorError: The change is not valid.
    """
    try:
        return ChangeUnits(
            units=ChangeAsset(
                # The link carries this ID, so opening it twice changes the
                # balance once.
                request=RequestId(f"link-{time.time_ns()}"),
                change=change,
                asset=AssetName(asset),
                quantity=Amount.parse(quantity),
                account=AccountName(account),
                owner=None if owner is None else PrincipalId(owner),
            )
        )
    except ValidationError as error:
        raise ConnectorError(f"This change is not valid: {error}") from error
