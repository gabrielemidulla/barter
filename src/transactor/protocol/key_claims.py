"""Proof that whoever registers a key can also sign with it."""

from typing import Literal

from transactor.protocol.ids import ExchangeId, KeyId
from transactor.protocol.keys import InvalidSignatureError, PublicKey, Token
from transactor.protocol.statements import Signer
from transactor.protocol.struct import Struct

_PURPOSE = "transactor-key+jws"


class KeyClaim(Struct):
    format: Literal["transactor.key.v1"] = "transactor.key.v1"
    exchange: ExchangeId
    login: str
    """The login that will use this key."""
    key: KeyId


def claim_key(signer: Signer, exchange: ExchangeId, login: str, key: PublicKey) -> Token:
    """The new key signs its own claim. In a routine change the old key signs it as well."""
    return signer.sign(KeyClaim(exchange=exchange, login=login, key=key.id), _PURPOSE)


def check_claim(token: Token, signer: PublicKey, expected: KeyClaim) -> None:
    if signer.open(token, KeyClaim, _PURPOSE) != expected:
        raise InvalidSignatureError("the key was claimed for another exchange, login or key")
