"""One way to turn data into bytes.

So both sides always compute the same hash.
"""

import hashlib
import re
import secrets

from pydantic import JsonValue
import rfc8785

from transactor.protocol.base import Struct, Text


class Digest(Text):
    """A SHA-256 hash in lowercase hexadecimal."""

    pattern = re.compile(r"[0-9a-f]{64}")


class Salt(Text):
    """A random value hashed together with content.

    This way, nobody can guess the content.
    """

    pattern = re.compile(r"[0-9a-f]{64}")

    @classmethod
    def random(cls) -> "Salt":
        """A new salt from a secure random source."""
        return cls(secrets.token_hex(32))


def canonical_json(value: Struct | JsonValue) -> bytes:
    """RFC 8785 JSON. Floating-point numbers are refused."""
    data: JsonValue = (
        value.model_dump(mode="json") if isinstance(value, Struct) else value
    )
    _refuse_floats(data)
    return rfc8785.dumps(data)  # pyright: ignore[reportArgumentType]


def digest(kind: str, value: Struct | JsonValue) -> Digest:
    """Hash a value.

    The kind keeps, say, a mandate's hash from passing as a receipt's.
    """
    return Digest(
        hashlib.sha256(
            kind.encode() + b"\n" + canonical_json(value)
        ).hexdigest()
    )


def salted_digest(kind: str, value: Struct | JsonValue, salt: Salt) -> Digest:
    """Hash a value together with a salt, so it cannot be guessed."""
    data: JsonValue = (
        value.model_dump(mode="json") if isinstance(value, Struct) else value
    )
    return digest(kind, {"content": data, "salt": salt})


def _refuse_floats(value: JsonValue) -> None:
    if isinstance(value, float):
        raise ValueError(
            "floating-point numbers are not allowed; write amounts as strings"
        )
    if isinstance(value, dict):
        for item in value.values():
            _refuse_floats(item)
    elif isinstance(value, list):
        for item in value:
            _refuse_floats(item)
