"""Says in plain sentences what a deal would do.

The signed preview is exact but hard to read, for people and for models. Every
part of it is put into words here. A preview with a part that we do not know is
neither shown nor signed, so nothing can hide in it.
"""

from collections.abc import Sequence
import json
from typing import Literal

from pydantic import JsonValue, ValidationError

from transactor.connector.errors import DishonestError
from transactor.protocol import base, canonical
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.base import Struct, Timestamp
from transactor.protocol.envelope import Party
from transactor.protocol.ids import (
    AccountName,
    AgentId,
    AssetName,
    Currency,
    Name,
    PrincipalId,
    ServiceName,
    TransactionId,
)


class _Asset(Struct):
    issuer: PrincipalId
    name: AssetName


class _Account(Struct):
    owner: PrincipalId | TransactionId
    name: AccountName


class _Unlock(Struct):
    signers: tuple[PrincipalId, ...]
    to: PrincipalId
    not_before: Timestamp | None


class _Hold(Struct):
    kind: Literal["hold"]
    asset: _Asset
    quantity: Amount
    source: _Account
    target: _Account
    escrow: tuple[_Unlock, ...]


class _Moved(Struct):
    thing: _Asset | Currency
    quantity: Amount


class _Call(Struct):
    kind: Literal["call"]
    service: ServiceName
    operation: Name
    request: dict[str, JsonValue]
    final: bool
    wait_at_most_seconds: int
    moves: tuple[_Moved, ...]


class _Commitment(Struct):
    agent: AgentId
    amounts: tuple[Money, ...]


class _Condition(Struct):
    agent: AgentId
    account: _Account
    asset: _Asset
    at_least: Amount


class Preview(Struct):
    """What the exchange says a commit would do."""

    holds: tuple[_Hold, ...]
    calls: tuple[_Call, ...]
    commitments: tuple[_Commitment, ...]
    conditions: tuple[_Condition, ...]


class Words:
    """Uses the roles of the parties instead of their long IDs."""

    def __init__(
        self,
        preview: Preview,
        transaction: TransactionId,
        parties: Sequence[Party],
    ):
        self._preview = preview
        self._transaction = transaction
        self._parties = parties

    def effects(self) -> list[str]:
        """What a commit does, in order."""
        return [
            *(self._hold(hold) for hold in self._preview.holds),
            *(self._call(call) for call in self._preview.calls),
        ]

    def conditions(self) -> list[str]:
        """What must be true to sign and to commit."""
        return [
            f"{self._agent(item.agent)} has at least"
            f" {self._units(item.at_least, item.asset)} free in"
            f" {self._account(item.account)}"
            for item in self._preview.conditions
        ]

    def limits(self) -> dict[str, list[str]]:
        """What each role uses up of its owner's limits."""
        found: dict[str, list[str]] = {}
        for item in self._preview.commitments:
            amounts = found.setdefault(self._agent(item.agent), [])
            amounts += [
                f"{money.amount} {money.currency}" for money in item.amounts
            ]
        return found

    def final_steps(self) -> list[str]:
        """The steps that cannot be undone."""
        return [
            f"{call.service} {call.operation}"
            for call in self._preview.calls
            if call.final
        ]

    def _hold(self, hold: _Hold) -> str:
        said = (
            f"{self._units(hold.quantity, hold.asset)} move from"
            f" {self._account(hold.source)} to {self._account(hold.target)}"
        )
        return ". ".join([said, *(self._unlock(rule) for rule in hold.escrow)])

    def _unlock(self, rule: _Unlock) -> str:
        signers = " and ".join(self.who(signer) for signer in rule.signers)
        together = " together" if len(rule.signers) > 1 else ""
        what = (
            "take them back"
            if rule.signers == (rule.to,)
            else f"send them to {self.who(rule.to)}"
        )
        start = (
            ""
            if rule.not_before is None
            else f", from {base.write_time(rule.not_before)}"
        )
        return f"From there, {signers}{together} can {what}{start}"

    def _call(self, call: _Call) -> str:
        moved = ", ".join(self._moved(each) for each in call.moves)
        request = json.dumps(call.request, ensure_ascii=False)
        return (
            f"The service {call.service} is asked to {call.operation}:"
            f" {request}"
            + (f". This moves {moved}" if moved else "")
            + f". It gets up to {call.wait_at_most_seconds} seconds"
            + (". It cannot be undone" if call.final else "")
        )

    def _moved(self, moved: _Moved) -> str:
        if isinstance(moved.thing, _Asset):
            return self._units(moved.quantity, moved.thing)
        return f"{moved.quantity} {moved.thing}"

    def _units(self, quantity: Amount, asset: _Asset) -> str:
        """Names units, always with their issuer.

        Anyone can give their units any name.
        """
        return f"{quantity} {asset.name} (issued by {self.who(asset.issuer)})"

    def _account(self, account: _Account) -> str:
        if isinstance(account.owner, TransactionId):
            mine = account.owner == self._transaction
            return (
                f"the {account.name} of"
                f" {'this deal' if mine else account.owner}"
            )
        return f"{self.who(account.owner)}'s {account.name} account"

    def who(self, principal: PrincipalId) -> str:
        """One owner can have several agents in a deal, and so several roles."""
        roles = [
            party.role
            for party in self._parties
            if party.principal == principal
        ]
        return "/".join(roles) or principal

    def _agent(self, agent: AgentId) -> str:
        return next(
            (party.role for party in self._parties if party.agent == agent),
            agent,
        )


def read_preview(preview: dict[str, JsonValue]) -> Preview:
    """Reads a preview.

    Raises:
        DishonestError: It has a part that this connector does not know.
    """
    try:
        return Preview.model_validate_json(canonical.canonical_json(preview))
    except (ValidationError, ValueError) as error:
        raise DishonestError(
            "This connector does not understand what the deal would do. It may"
            " need an update."
        ) from error
