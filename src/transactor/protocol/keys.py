"""Ed25519 keys, and the one way this project signs.

JWS compact form with canonical JSON.
"""

import base64
from collections.abc import Callable
import json
import re
from typing import Any

from joserfc import jws
from joserfc.errors import JoseError
from joserfc.jwk import OKPKey
from pydantic import Field, ValidationError, field_validator

from transactor.protocol import canonical
from transactor.protocol.base import Struct, Text
from transactor.protocol.ids import KeyId

_ALGORITHM = "Ed25519"
_MAX_TOKEN = 1_000_000
_MAX_HEADER = 400

_FIELD = 2**255 - 19
_WEAK_POINTS = {
    # Anyone can make signatures that pass for these keys. See RFC 8032, section
    # 5.1.7.
    0,
    1,
    _FIELD - 1,
    int.from_bytes(
        bytes.fromhex(
            "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"
        ),
        "little",
    ),
    int.from_bytes(
        bytes.fromhex(
            "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a"
        ),
        "little",
    ),
}


class InvalidSignatureError(Exception):
    """The signature, or something it covers, is not what it claims to be."""


class KeyMaterial(Text):
    """The 32 bytes of a public key, in unpadded URL-safe base64."""

    pattern = re.compile(r"[0-9A-Za-z_-]{43}")

    @property
    def raw(self) -> bytes:
        """The decoded bytes."""
        return _decode(self)


class Token(Text):
    """A signed message: header, payload and signature, separated by dots."""

    pattern = re.compile(r"[0-9A-Za-z_-]+\.[0-9A-Za-z_-]+\.[0-9A-Za-z_-]{86}")


class PublicKey(Struct):
    """A public key that checks signatures. Weak keys are refused."""

    x: KeyMaterial = Field(description="The public key, as in an RFC 8037 JWK")

    @field_validator("x")
    @classmethod
    def _check(cls, x: KeyMaterial) -> KeyMaterial:
        point = int.from_bytes(x.raw, "little") % 2**255
        if _encode(x.raw) != x or point >= _FIELD or point in _WEAK_POINTS:
            raise ValueError("not a usable Ed25519 public key")
        return x

    @property
    def id(self) -> KeyId:
        """The thumbprint of the key."""
        return KeyId(self._jwk().thumbprint())

    def _jwk(self) -> OKPKey:
        return OKPKey.import_key({"kty": "OKP", "crv": _ALGORITHM, "x": self.x})

    def open[T: Struct](
        self, token: Token, payload: type[T], purpose: str
    ) -> T:
        """Check a signed message and return what it says.

        The purpose is part of what was signed, so a receipt can never pass as a
        statement.

        Raises:
            InvalidSignatureError: The message is too long, was signed by
                another key or for another purpose, or is not in the expected
                canonical form.
        """
        if len(token) > _MAX_TOKEN:
            raise InvalidSignatureError("the signed message is too long")
        # Before the library sees it, so that only one exact header is ever
        # accepted.
        if not _has_header(token, _header(self.id, purpose)):
            raise InvalidSignatureError(
                "signed for another purpose or by another key"
            )
        try:
            opened = jws.deserialize_compact(
                token, self._jwk(), algorithms=[_ALGORITHM]
            )
        except (JoseError, ValueError) as error:
            raise InvalidSignatureError(
                "the signature does not match"
            ) from error
        try:
            value = payload.model_validate_json(opened.payload)
            unchanged = canonical.canonical_json(value) == opened.payload
        except (ValidationError, ValueError) as error:
            raise InvalidSignatureError(
                "the message is not in the expected format"
            ) from error
        if not unchanged:
            raise InvalidSignatureError("the message is not in canonical form")
        return value


def open_self_signed[T: Struct](
    token: Token,
    payload: type[T],
    purpose: str,
    signer: Callable[[T], PublicKey],
) -> T:
    """For a message that names the key it was signed with.

    Whether to trust that key is another question.
    """
    try:
        claimed = payload.model_validate_json(_decode(token.split(".")[1]))
    except (ValidationError, ValueError) as error:
        raise InvalidSignatureError(
            "the message is not in the expected format"
        ) from error
    return signer(claimed).open(token, payload, purpose)


class PrivateKey:
    """Stays with whoever created it. It never appears in logs or messages."""

    __slots__ = ("_jwk", "public")

    def __init__(self, jwk: OKPKey) -> None:
        if not jwk.is_private or jwk.curve_name != _ALGORITHM:
            raise ValueError("an Ed25519 private key is needed")
        self._jwk = jwk
        self.public = PublicKey(
            x=KeyMaterial(str(jwk.as_dict(private=False)["x"]))
        )

    @classmethod
    def generate(cls) -> "PrivateKey":
        """A new random key."""
        return cls(OKPKey.generate_key(_ALGORITHM))

    @classmethod
    def from_json(cls, text: str) -> "PrivateKey":
        """Read a private JWK, as written by `to_json`."""
        data: Any = json.loads(text)
        return cls(OKPKey.import_key(data))

    def to_json(self) -> str:
        """The secret itself. Only for the file that keeps it."""
        return json.dumps(self._jwk.as_dict(private=True))

    def __repr__(self) -> str:
        return f"PrivateKey({self.public.id})"

    def sign(self, message: Struct, purpose: str) -> Token:
        """Sign a message for one purpose."""
        header = _header(self.public.id, purpose)
        return Token(
            jws.serialize_compact(
                header,
                canonical.canonical_json(message),
                self._jwk,
                algorithms=[_ALGORITHM],
            )
        )


def _header(key: KeyId, purpose: str) -> dict[str, Any]:
    return {"alg": _ALGORITHM, "kid": str(key), "typ": purpose}


def _has_header(token: Token, expected: dict[str, Any]) -> bool:
    encoded = token.partition(".")[0]
    if len(encoded) > _MAX_HEADER:
        return False
    try:
        return json.loads(_decode(encoded)) == expected
    except ValueError:
        return False


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
