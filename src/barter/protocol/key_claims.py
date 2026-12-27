"""Proof that whoever registers a key can also sign with it."""

from typing import Literal

from barter.protocol.base import Struct
from barter.protocol.ids import ExchangeId, KeyId
from barter.protocol.keys import InvalidSignatureError, PublicKey, Token
from barter.protocol.statements import Signer

_PURPOSE = "barter-key+jws"


class KeyClaim(Struct):
    """What a key signs to show that a login will use it.

    Attributes:
        login: The login that will use this key.
    """

    format: Literal["barter.key.v1"] = "barter.key.v1"
    exchange: ExchangeId
    login: str
    key: KeyId


def claim_key(
    signer: Signer, exchange: ExchangeId, login: str, key: PublicKey
) -> Token:
    """The new key signs its own claim.

    In a routine change the old key signs it as well.
    """
    return signer.sign(
        KeyClaim(exchange=exchange, login=login, key=key.id), _PURPOSE
    )


def check_claim(token: Token, signer: PublicKey, expected: KeyClaim) -> None:
    """Check that a token is this claim, signed by this key.

    Raises:
        InvalidSignatureError: The signature is wrong, or the claim differs.
    """
    if signer.open(token, KeyClaim, _PURPOSE) != expected:
        raise InvalidSignatureError(
            "the key was claimed for another exchange, login or key"
        )
