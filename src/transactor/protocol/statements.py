"""What a party signs: a short statement about the shared envelope."""

from enum import StrEnum
from typing import Literal, Protocol, Self

from pydantic import model_validator

from transactor.protocol.base import Struct
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import KeyId
from transactor.protocol.keys import InvalidSignatureError, PublicKey, Token

_PURPOSE = "transactor-statement+jws"


class Action(StrEnum):
    """The step of a deal that a statement signs."""

    PROPOSE = "propose"
    ACCEPT = "accept"
    REJECT = "reject"
    WITHDRAW = "withdraw"
    COMMIT = "commit"


# Actions that agree to something, and so need a mandate.
COMMITTING_ACTIONS = frozenset({Action.PROPOSE, Action.ACCEPT, Action.COMMIT})


class Statement(Struct):
    """One party's signed step on one envelope.

    A committing action must name a mandate. Only a rejection can carry a
    suggestion.

    Attributes:
        envelope: The hash of the envelope.
        key: The key that signs.
        mandate: The hash of the signer's own mandate. Backing out needs none,
            so it works after a revocation.
        suggestion: The hash of suggested terms, when rejecting.
    """

    format: Literal["transactor.statement.v1"] = "transactor.statement.v1"
    envelope: Digest
    action: Action
    key: KeyId
    mandate: Digest | None = None
    suggestion: Digest | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.action in COMMITTING_ACTIONS and self.mandate is None:
            raise ValueError(
                f"to {self.action}, a statement must name a mandate"
            )
        if self.action is not Action.REJECT and self.suggestion is not None:
            raise ValueError("only a rejection can suggest other terms")
        return self


class SignedStatement(Struct):
    """A statement whose signature has been checked.

    Create it with `sign` or `check`.
    """

    statement: Statement
    token: Token


class Signer(Protocol):
    """Whatever holds an agent's key: memory, a file, or a key service."""

    @property
    def public(self) -> PublicKey:
        """The public half of the key."""
        ...

    def sign(self, message: Struct, purpose: str) -> Token:
        """Sign a message for one purpose."""
        ...


def sign(
    signer: Signer,
    envelope: Digest,
    action: Action,
    *,
    mandate: Digest | None = None,
    suggestion: Digest | None = None,
) -> SignedStatement:
    """Build a statement about an envelope and sign it.

    Args:
        signer: Holds the agent's key.
        envelope: The hash of the envelope.
        action: The step that is signed.
        mandate: The hash of the signer's mandate. Needed to propose, accept or
            commit.
        suggestion: The hash of suggested terms. Only for a rejection.

    Returns:
        The statement with its token.

    Raises:
        ValueError: The mandate or suggestion does not fit the action.
    """
    statement = Statement(
        envelope=envelope,
        action=action,
        key=signer.public.id,
        mandate=mandate,
        suggestion=suggestion,
    )
    return SignedStatement(
        statement=statement, token=signer.sign(statement, _PURPOSE)
    )


def check(token: Token, key: PublicKey) -> SignedStatement:
    """Open a statement and check who signed it.

    Raises:
        InvalidSignatureError: This key did not sign the statement, or it names
            another key.
    """
    statement = key.open(token, Statement, _PURPOSE)
    if statement.key != key.id:
        raise InvalidSignatureError("the statement names another key")
    return SignedStatement(statement=statement, token=token)
