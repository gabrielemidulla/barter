import base64
from datetime import timedelta
import json

from pydantic import ValidationError
import pytest

from tests.helpers import NOW, SALT
from transactor.protocol import canonical, statements
from transactor.protocol.canonical import Digest
from transactor.protocol.envelope import Envelope, Party, TemplateRef
from transactor.protocol.ids import (
    AgentId,
    ExchangeId,
    PrincipalId,
    RoleName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import (
    InvalidSignatureError,
    KeyMaterial,
    PrivateKey,
    PublicKey,
    Token,
)
from transactor.protocol.statements import Statement, StatementKind

ENVELOPE = Digest("ab" * 32)
MANDATE = Digest("cd" * 32)


def test_a_signature_can_be_checked() -> None:
    key = PrivateKey.generate()
    signed = statements.sign(
        key, ENVELOPE, StatementKind.ACCEPT, mandate=MANDATE
    )
    assert (
        statements.check(signed.token, key.public).statement == signed.statement
    )


def test_another_key_is_refused() -> None:
    signed = statements.sign(
        PrivateKey.generate(), ENVELOPE, StatementKind.ACCEPT, mandate=MANDATE
    )
    with pytest.raises(InvalidSignatureError):
        statements.check(signed.token, PrivateKey.generate().public)


def test_an_acceptance_cannot_become_a_commit() -> None:
    key = PrivateKey.generate()
    signed = statements.sign(
        key, ENVELOPE, StatementKind.ACCEPT, mandate=MANDATE
    )
    header, _, signature = signed.token.split(".")
    changed = signed.statement.model_copy(update={"kind": StatementKind.COMMIT})
    payload = (
        base64.urlsafe_b64encode(canonical.canonical_json(changed))
        .rstrip(b"=")
        .decode()
    )
    with pytest.raises(InvalidSignatureError):
        statements.check(Token(f"{header}.{payload}.{signature}"), key.public)


def test_a_message_signed_for_another_purpose_is_refused() -> None:
    key = PrivateKey.generate()
    statement = Statement(
        envelope=ENVELOPE,
        kind=StatementKind.ACCEPT,
        key=key.public.id,
        mandate=MANDATE,
    )
    with pytest.raises(InvalidSignatureError, match="purpose"):
        statements.check(key.sign(statement, "something-else"), key.public)


def test_a_statement_naming_another_key_is_refused() -> None:
    key, other = PrivateKey.generate(), PrivateKey.generate()
    statement = Statement(
        envelope=ENVELOPE,
        kind=StatementKind.ACCEPT,
        key=other.public.id,
        mandate=MANDATE,
    )
    with pytest.raises(InvalidSignatureError, match="another key"):
        statements.check(
            key.sign(statement, "transactor-statement+jws"), key.public
        )


def test_agreeing_needs_a_mandate_and_backing_out_does_not() -> None:
    key = PrivateKey.generate()
    statements.sign(key, ENVELOPE, StatementKind.WITHDRAW)
    with pytest.raises(ValidationError, match="mandate"):
        statements.sign(key, ENVELOPE, StatementKind.COMMIT)


def test_only_a_rejection_can_suggest_terms() -> None:
    key = PrivateKey.generate()
    statements.sign(key, ENVELOPE, StatementKind.REJECT, suggestion=MANDATE)
    with pytest.raises(ValidationError, match="suggest"):
        statements.sign(
            key,
            ENVELOPE,
            StatementKind.ACCEPT,
            mandate=MANDATE,
            suggestion=MANDATE,
        )


def test_a_private_key_survives_saving_and_never_prints_itself() -> None:
    key = PrivateKey.generate()
    text = key.to_json()
    assert PrivateKey.from_json(text).public == key.public
    assert json.loads(text)["d"] not in repr(key)


def test_floats_are_never_hashed() -> None:
    with pytest.raises(ValueError, match="floating-point"):
        canonical.digest("test", {"prices": [{"amount": 27.5}]})


def test_the_kind_and_the_salt_change_the_hash() -> None:
    assert canonical.digest("a", {}) != canonical.digest("b", {})
    assert canonical.salted_digest("a", {}, SALT) != canonical.digest("a", {})


def _envelope(*parties: tuple[str, str]) -> Envelope:
    return Envelope(
        exchange=ExchangeId("exc_test"),
        transaction=TransactionId("txn_1"),
        template=TemplateRef(
            name=TemplateName("purchase-order"), version=1, hash=MANDATE
        ),
        parties=tuple(
            Party(
                role=RoleName(role),
                agent=AgentId(agent),
                principal=PrincipalId("prn_one"),
            )
            for role, agent in parties
        ),
        content=ENVELOPE,
        expires_at=NOW + timedelta(days=1),
    )


def test_an_envelope_reads_back_with_the_same_hash() -> None:
    envelope = _envelope(("buyer", "agt_atlas"), ("seller", "agt_nova"))
    again = Envelope.model_validate_json(canonical.canonical_json(envelope))
    assert again.hash() == envelope.hash()


def test_an_agent_cannot_deal_with_itself() -> None:
    with pytest.raises(ValidationError, match="itself"):
        _envelope(("buyer", "agt_atlas"), ("seller", "agt_atlas"))


def test_ids_of_different_kinds_do_not_mix() -> None:
    with pytest.raises(ValueError, match="AgentId"):
        AgentId("txn_1")


def test_times_have_one_form() -> None:
    data = _envelope(("buyer", "agt_atlas")).model_dump(mode="json")
    assert data["expires_at"] == "2026-12-27T09:00:00.000000Z"
    for other in (
        "2026-12-27T09:00:00Z",
        "2026-12-27T10:00:00.000000+01:00",
        "2026-12-27",
        "0001-01-01T00:00:00+14:00",
    ):
        with pytest.raises(ValidationError):
            Envelope.model_validate_json(
                json.dumps(data | {"expires_at": other})
            )


@pytest.mark.parametrize(
    "header",
    [
        b"[]",
        b"null",
        b"{}",
        b"\xff",
        b'{"alg":"Ed25519","crit":1}',
        b'{"alg":"none"}',
        b"[" * 9000,
    ],
)
def test_strange_headers_are_refused_cleanly(header: bytes) -> None:
    key = PrivateKey.generate()
    _, payload, signature = statements.sign(
        key, ENVELOPE, StatementKind.WITHDRAW
    ).token.split(".")
    encoded = base64.urlsafe_b64encode(header).rstrip(b"=").decode()
    with pytest.raises(InvalidSignatureError):
        statements.check(Token(f"{encoded}.{payload}.{signature}"), key.public)


@pytest.mark.parametrize(
    "raw",
    [
        bytes(32),
        b"\x01" + bytes(31),
        b"\x01" + bytes(30) + b"\x80",
        b"\xff" * 32,
        bytes.fromhex(
            "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"
        ),
    ],
)
def test_keys_that_anyone_could_sign_for_are_refused(raw: bytes) -> None:
    with pytest.raises(ValidationError, match="usable"):
        PublicKey(
            x=KeyMaterial(base64.urlsafe_b64encode(raw).rstrip(b"=").decode())
        )


def test_a_key_has_one_spelling() -> None:
    x = str(PrivateKey.generate().public.x)
    alphabet = (
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    )
    other = x[:-1] + alphabet[alphabet.index(x[-1]) + 1]
    with pytest.raises(ValidationError, match="usable"):
        PublicKey(x=KeyMaterial(other))
