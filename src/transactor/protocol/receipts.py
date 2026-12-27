"""Signed proof of what was agreed and how it ended, checkable offline."""

from enum import StrEnum
from typing import Literal

from pydantic import Field

from transactor.protocol import statements
from transactor.protocol.base import Struct, Timestamp
from transactor.protocol.canonical import Digest
from transactor.protocol.envelope import Content, Envelope
from transactor.protocol.ids import AgentId, KeyId
from transactor.protocol.keys import (
    InvalidSignatureError,
    PrivateKey,
    PublicKey,
    Token,
)
from transactor.protocol.statements import AGREEING, StatementKind

_PURPOSE = "transactor-receipt+jws"


class Outcome(StrEnum):
    """How a deal ended."""

    COMMITTED = "committed"
    CANCELLED = "cancelled"
    ROLLED_BACK = "rolled-back"


class RecordedSignature(Struct):
    """A party's signature, as the exchange recorded it.

    Attributes:
        key: The signer's public key at that time.
        token: The signed statement.
        recorded_at: By the exchange's clock.
        approved_by_principal: The mandate asked for a person's approval, and it
            was given.
    """

    agent: AgentId
    key: PublicKey
    token: Token
    recorded_at: Timestamp
    approved_by_principal: bool = False


class OperatorResult(Struct):
    """A result that an operator supplied.

    The exchange could not learn it itself.

    Attributes:
        call: The position of the call in the plan.
        undo: Whether it is about undoing the call.
        done: Whether it happened.
    """

    call: int = Field(ge=0)
    undo: bool
    done: bool


class Receipt(Struct):
    """What the exchange signs when a deal has ended.

    Attributes:
        reason: Why the deal was cancelled.
        results: A salted hash of what the outside services answered.
        previous_entry: The log entry before this one, so entries cannot be
            reordered unseen.
    """

    format: Literal["transactor.receipt.v1"] = "transactor.receipt.v1"
    envelope: Envelope
    signatures: tuple[RecordedSignature, ...] = Field(min_length=1)
    outcome: Outcome
    reason: str | None = None
    results: Digest
    operator_results: tuple[OperatorResult, ...] = ()
    ended_at: Timestamp
    previous_entry: Digest
    simulated: bool = False


class SignedReceipt(Struct):
    """A receipt and the exchange's signature over it."""

    receipt: Receipt
    token: Token


def issue(receipt: Receipt, exchange_key: PrivateKey) -> SignedReceipt:
    """Sign a receipt with the exchange's key."""
    return SignedReceipt(
        receipt=receipt, token=exchange_key.sign(receipt, _PURPOSE)
    )


def verify(
    token: Token, exchange_key: PublicKey, content: Content | None = None
) -> Receipt:
    """Check a receipt, and optionally that it is about this content.

    The caller must already trust the exchange's key. A receipt proves which
    keys agreed to what, and what the exchange reported. It does not prove that
    goods arrived.

    Args:
        token: The signed receipt.
        exchange_key: The key of the exchange.
        content: What the deal said, if the caller has it.

    Returns:
        The receipt that the token holds.

    Raises:
        InvalidSignatureError: A signature is wrong, or the content or the
            signatures do not fit the receipt.
    """
    receipt = exchange_key.open(token, Receipt, _PURPOSE)
    envelope = receipt.envelope
    if content is not None and content.hash() != envelope.content:
        raise InvalidSignatureError("the content is not what was signed")

    signed: dict[StatementKind, list[AgentId]] = {
        kind: [] for kind in StatementKind
    }
    keys: dict[KeyId, AgentId] = {}
    for signature in receipt.signatures:
        statement = statements.check(signature.token, signature.key).statement
        if statement.envelope != envelope.hash():
            raise InvalidSignatureError("a signature is about another deal")
        if signature.agent not in envelope.agents:
            raise InvalidSignatureError("someone signed who is not a party")
        if (
            keys.setdefault(signature.key.id, signature.agent)
            != signature.agent
        ):
            raise InvalidSignatureError("two agents share one key")
        signed[statement.kind].append(signature.agent)
        # A commit that came too late is kept on the receipt of the cancelled
        # deal.
        late_allowed = (
            statement.kind is StatementKind.COMMIT
            and receipt.outcome is Outcome.CANCELLED
        )
        if (
            statement.kind in AGREEING
            and signature.recorded_at >= envelope.expires_at
            and not late_allowed
        ):
            raise InvalidSignatureError(
                "a signature was recorded after the deadline"
            )

    if signed[StatementKind.PROPOSE] != [envelope.initiator]:
        raise InvalidSignatureError("the initiator did not propose this deal")
    if receipt.outcome is not Outcome.CANCELLED:
        others = envelope.agents - {envelope.initiator}
        if sorted(signed[StatementKind.ACCEPT]) != sorted(others):
            raise InvalidSignatureError("not every party accepted")
        if signed[StatementKind.COMMIT] != [envelope.initiator]:
            raise InvalidSignatureError("the initiator did not commit")
        if signed[StatementKind.REJECT] or signed[StatementKind.WITHDRAW]:
            raise InvalidSignatureError("a party had backed out")
    return receipt
