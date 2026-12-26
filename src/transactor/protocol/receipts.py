"""Signed proof of what was agreed and how it ended, checkable offline."""

from enum import StrEnum
from typing import Literal

from pydantic import Field

from transactor.protocol.canonical import Digest
from transactor.protocol.envelope import Content, Envelope
from transactor.protocol.ids import AgentId, KeyId
from transactor.protocol.keys import InvalidSignatureError, PrivateKey, PublicKey, Token
from transactor.protocol.statements import COMMITTING_ACTIONS, Action, check
from transactor.protocol.struct import Struct, Timestamp

_PURPOSE = "transactor-receipt+jws"


class Outcome(StrEnum):
    COMMITTED = "committed"
    CANCELLED = "cancelled"
    ROLLED_BACK = "rolled-back"


class RecordedSignature(Struct):
    agent: AgentId
    key: PublicKey
    token: Token
    recorded_at: Timestamp
    approved_by_principal: bool = False
    """The mandate asked for a person's approval, and it was given."""


class OperatorResult(Struct):
    """A result that an operator supplied, because the exchange could not learn it itself."""

    effect: int = Field(ge=0)
    undo: bool
    done: bool


class Receipt(Struct):
    format: Literal["transactor.receipt.v1"] = "transactor.receipt.v1"
    envelope: Envelope
    signatures: tuple[RecordedSignature, ...] = Field(min_length=1)
    outcome: Outcome
    reason: str | None = None
    results: Digest
    """A salted hash of what the outside services answered."""
    operator_results: tuple[OperatorResult, ...] = ()
    ended_at: Timestamp
    previous_entry: Digest
    """The log entry before this one, so entries cannot be reordered unseen."""
    simulated: bool = False


class SignedReceipt(Struct):
    receipt: Receipt
    token: Token


def issue(receipt: Receipt, exchange_key: PrivateKey) -> SignedReceipt:
    return SignedReceipt(receipt=receipt, token=exchange_key.sign(receipt, _PURPOSE))


def verify(token: Token, exchange_key: PublicKey, content: Content | None = None) -> Receipt:
    """Check a receipt, and optionally that it is about this content.

    The caller must already trust the exchange's key. A receipt proves which keys agreed
    to what, and what the exchange reported. It does not prove that goods arrived.
    """
    receipt = exchange_key.open(token, Receipt, _PURPOSE)
    envelope = receipt.envelope
    if content is not None and content.hash() != envelope.content:
        raise InvalidSignatureError("the content is not what was signed")

    signed: dict[Action, list[AgentId]] = {action: [] for action in Action}
    keys: dict[KeyId, AgentId] = {}
    for signature in receipt.signatures:
        statement = check(signature.token, signature.key).statement
        if statement.envelope != envelope.hash():
            raise InvalidSignatureError("a signature is about another deal")
        if signature.agent not in envelope.agents:
            raise InvalidSignatureError("someone signed who is not a party")
        if keys.setdefault(signature.key.id, signature.agent) != signature.agent:
            raise InvalidSignatureError("two agents share one key")
        signed[statement.action].append(signature.agent)
        # A commit that came too late is kept on the receipt of the cancelled deal.
        late_allowed = statement.action is Action.COMMIT and receipt.outcome is Outcome.CANCELLED
        if (
            statement.action in COMMITTING_ACTIONS
            and signature.recorded_at >= envelope.expires_at
            and not late_allowed
        ):
            raise InvalidSignatureError("a signature was recorded after the deadline")

    if signed[Action.PROPOSE] != [envelope.initiator]:
        raise InvalidSignatureError("the initiator did not propose this deal")
    if receipt.outcome is not Outcome.CANCELLED:
        others = envelope.agents - {envelope.initiator}
        if sorted(signed[Action.ACCEPT]) != sorted(others):
            raise InvalidSignatureError("not every party accepted")
        if signed[Action.COMMIT] != [envelope.initiator]:
            raise InvalidSignatureError("the initiator did not commit")
        if signed[Action.REJECT] or signed[Action.WITHDRAW]:
            raise InvalidSignatureError("a party had backed out")
    return receipt
