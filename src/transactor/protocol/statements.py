"""What a party signs: a short statement about the shared envelope."""

from enum import StrEnum
from typing import Literal, Protocol, Self

from pydantic import model_validator

from transactor.protocol.base import Struct
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import KeyId
from transactor.protocol.keys import InvalidSignatureError, PublicKey, Token

_PURPOSE = "transactor-statement+jws"


class StatementKind(StrEnum):
    """What an agent does with a deal by signing."""

    PROPOSE = "propose"
    ACCEPT = "accept"
    REJECT = "reject"
    WITHDRAW = "withdraw"
    COMMIT = "commit"


# What agrees to a deal, and so needs a mandate.
AGREEING = frozenset(
    {StatementKind.PROPOSE, StatementKind.ACCEPT, StatementKind.COMMIT}
)


class Statement(Struct):
    """One party's signed step on one envelope.

    It must name a mandate if it agrees to the deal. Only a rejection can carry
    a suggestion.

    Attributes:
        envelope: The hash of the envelope.
        key: The key that signs.
        mandate: The hash of the signer's own mandate. Backing out needs none,
            so it works after a revocation.
        suggestion: The hash of suggested terms, when rejecting.
    """

    format: Literal["transactor.statement.v1"] = "transactor.statement.v1"
    envelope: Digest
    kind: StatementKind
    key: KeyId
    mandate: Digest | None = None
    suggestion: Digest | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.kind in AGREEING and self.mandate is None:
            raise ValueError(f"to {self.kind}, a statement must name a mandate")
        if (
            self.kind is not StatementKind.REJECT
            and self.suggestion is not None
        ):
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
    kind: StatementKind,
    *,
    mandate: Digest | None = None,
    suggestion: Digest | None = None,
) -> SignedStatement:
    """Build a statement about an envelope and sign it.

    Args:
        signer: Holds the agent's key.
        envelope: The hash of the envelope.
        kind: What the agent does with the deal.
        mandate: The hash of the signer's mandate. Needed to propose, accept or
            commit.
        suggestion: The hash of suggested terms. Only for a rejection.

    Returns:
        The statement with its token.

    Raises:
        ValueError: The mandate or suggestion does not fit the kind.
    """
    statement = Statement(
        envelope=envelope,
        kind=kind,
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
