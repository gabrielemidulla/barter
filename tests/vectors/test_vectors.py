"""The published examples stay correct.

This holds also for someone who does not use this package.
"""

import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import pytest
import rfc8785

from tests.vectors import generate
from tests.vectors.generate import FOLDER
from transactor.protocol import receipts, statements
from transactor.protocol.envelope import Content
from transactor.protocol.keys import (
    InvalidSignatureError,
    KeyMaterial,
    PublicKey,
    Token,
)


def load(name: str) -> Any:
    return json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _independently_valid(token: str, public_key: str) -> bool:
    signed, _, signature = token.rpartition(".")
    key = Ed25519PublicKey.from_public_bytes(_decode(public_key))
    try:
        key.verify(_decode(signature), signed.encode())
    except InvalidSignature:
        return False
    return True


def test_the_files_are_up_to_date() -> None:
    for file, text in generate.documents().items():
        assert (FOLDER / file).read_text(encoding="utf-8") == text


def test_hashes_can_be_computed_without_this_package() -> None:
    data = load("hashes")
    for example in data["examples"]:
        assert rfc8785.dumps(example["value"]).decode() == example["canonical"]
        joined = f"{example['kind']}\n{example['canonical']}"
        assert hashlib.sha256(joined.encode()).hexdigest() == example["sha256"]

    envelope, content = data["envelope"], data["content"]
    salt = content["value"].pop("salt")
    for item, value in (
        (envelope, envelope["value"]),
        (content, {"content": content["value"], "salt": salt}),
    ):
        joined = item["kind"].encode() + b"\n" + rfc8785.dumps(value)
        assert hashlib.sha256(joined).hexdigest() == item["sha256"]


def test_statements_can_be_checked_without_this_package() -> None:
    data = load("statements")
    for item in data["valid"]:
        assert _independently_valid(item["token"], item["public_key"])
        assert (
            json.loads(_decode(item["token"].split(".")[1]))
            == item["statement"]
        )
        thumbprint = rfc8785.dumps(
            {"crv": "Ed25519", "kty": "OKP", "x": item["public_key"]}
        )
        key_id = base64.urlsafe_b64encode(hashlib.sha256(thumbprint).digest())
        assert key_id.rstrip(b"=").decode() == item["key_id"]


def test_this_package_agrees_about_statements() -> None:
    data = load("statements")
    for item in data["valid"]:
        key = PublicKey(x=KeyMaterial(item["public_key"]))
        signed = statements.check(Token(item["token"]), key)
        assert signed.statement.model_dump(mode="json") == item["statement"]
    for item in data["refused"]:
        with pytest.raises(InvalidSignatureError):
            statements.check(
                Token(item["token"]),
                PublicKey(x=KeyMaterial(item["public_key"])),
            )


def test_receipts() -> None:
    data = load("receipts")
    key = PublicKey(x=KeyMaterial(data["exchange_public_key"]))
    content = Content.model_validate_json(json.dumps(data["content"]))
    for item in data["valid"]:
        assert _independently_valid(item["token"], data["exchange_public_key"])
        assert (
            receipts.verify(Token(item["token"]), key, content).outcome
            == item["outcome"]
        )
    for item in data["refused"]:
        # The exchange's own signature is fine. What it claims is not.
        assert _independently_valid(item["token"], data["exchange_public_key"])
        with pytest.raises(InvalidSignatureError):
            receipts.verify(Token(item["token"]), key)
