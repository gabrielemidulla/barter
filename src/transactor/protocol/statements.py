"""What a party signs: a short statement about the shared envelope."""

from enum import StrEnum
from typing import Literal, Protocol, Self

from pydantic import model_validator

from transactor.protocol.canonical import Digest
from transactor.protocol.ids import KeyId
from transactor.protocol.keys import InvalidSignatureError, PublicKey, Token
from transactor.protocol.struct import Struct

_PURPOSE = "transactor-statement+jws"


class Action(StrEnum):
    PROPOSE = "propose"
    ACCEPT = "accept"
    REJECT = "reject"
    WITHDRAW = "withdraw"
    COMMIT = "commit"


COMMITTING_ACTIONS = frozenset({Action.PROPOSE, Action.ACCEPT, Action.COMMIT})
"""Actions that agree to something, and so need a mandate."""


class Statement(Struct):
    format: Literal["transactor.statement.v1"] = "transactor.statement.v1"
    envelope: Digest
    action: Action
    key: KeyId
    mandate: Digest | None = None
    """The signer's own mandate. Backing out needs none, so it works after a revocation."""
    suggestion: Digest | None = None
    """The hash of suggested terms, when rejecting."""

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.action in COMMITTING_ACTIONS and self.mandate is None:
            raise ValueError(f"to {self.action}, a statement must name a mandate")
        if self.action is not Action.REJECT and self.suggestion is not None:
            raise ValueError("only a rejection can suggest other terms")
        return self


class SignedStatement(Struct):
    """A statement whose signature has been checked. Create it with `sign` or `check`."""

    statement: Statement
    token: Token


class Signer(Protocol):
    """Whatever holds an agent's key: memory, a file, or a key service."""

    @property
    def public(self) -> PublicKey: ...

    def sign(self, message: Struct, purpose: str) -> Token: ...


def sign(
    signer: Signer,
    envelope: Digest,
    action: Action,
    *,
    mandate: Digest | None = None,
    suggestion: Digest | None = None,
) -> SignedStatement:
    statement = Statement(
        envelope=envelope,
        action=action,
        key=signer.public.id,
        mandate=mandate,
        suggestion=suggestion,
    )
    return SignedStatement(statement=statement, token=signer.sign(statement, _PURPOSE))


def check(token: Token, key: PublicKey) -> SignedStatement:
    """Raises InvalidSignatureError unless this key signed the statement."""
    statement = key.open(token, Statement, _PURPOSE)
    if statement.key != key.id:
        raise InvalidSignatureError("the statement names another key")
    return SignedStatement(statement=statement, token=token)
