"""Writes the published examples.

Run it only when the format changes:

uv run python -m tests.vectors.generate
"""

import base64
from datetime import UTC, datetime
import json
from pathlib import Path

from pydantic import JsonValue

from transactor.protocol import canonical
from transactor.protocol import receipts as protocol_receipts
from transactor.protocol import statements as protocol_statements
from transactor.protocol.canonical import Digest, Salt
from transactor.protocol.envelope import Content, Envelope, Party, TemplateRef
from transactor.protocol.ids import (
    AgentId,
    ExchangeId,
    PrincipalId,
    RoleName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import PrivateKey, Token
from transactor.protocol.receipts import Outcome, Receipt, RecordedSignature
from transactor.protocol.statements import SignedStatement, StatementKind

FOLDER = Path(__file__).parent


def _key(x: str, d: str) -> PrivateKey:
    return PrivateKey.from_json(
        json.dumps({"kty": "OKP", "crv": "Ed25519", "x": x, "d": d})
    )


# These keys are public on purpose. Never use them for anything else.
ATLAS = _key(
    "KJqkPo3SVJkhAiksR0KDazS8ANCHdJlnRUWYpoNqnPs",
    "l10cC98Z_AAbCXgUDaVuBBzBu7h9PMaJlcQjPohuoVw",
)
NOVA = _key(
    "r_VW4Nw4rmTjZJubEvM4k2YpGifPT2xKhRpQ2uFn0uo",
    "gIf9QU7G-fjwJbtvTi_Rv-52v1brfPJuMtR5LR36gV4",
)
EXCHANGE = _key(
    "RL501IKAOQzgb_osAiZHoBL3b21RTwnZU-Nm_dcDuCk",
    "X9AZLTyxmoF3upZGYvK3mVtOxLjg4GmzSptgrM03wtM",
)

SALT = Salt("5a" * 32)
CONTENT = Content(
    terms={
        "item": "sensor",
        "quantity": "50",
        "unit_price": {"amount": "27", "currency": "EUR"},
    },
    preview={"note": "Größe, 尺寸 and 📦 must survive"},
    salt=SALT,
)
ENVELOPE = Envelope(
    exchange=ExchangeId("exc_example"),
    transaction=TransactionId("txn_example"),
    template=TemplateRef(
        name=TemplateName("purchase-order"),
        version=1,
        hash=canonical.digest("example", "template"),
    ),
    parties=(
        Party(
            role=RoleName("buyer"),
            agent=AgentId("agt_atlas"),
            principal=PrincipalId("prn_atlas"),
        ),
        Party(
            role=RoleName("seller"),
            agent=AgentId("agt_nova"),
            principal=PrincipalId("prn_nova"),
        ),
    ),
    content=CONTENT.hash(),
    expires_at=datetime(2026, 12, 27, 9, 0, tzinfo=UTC),
)


def _signed(
    key: PrivateKey, kind: StatementKind, suggestion: Digest | None = None
) -> SignedStatement:
    backing_out = kind in {StatementKind.REJECT, StatementKind.WITHDRAW}
    mandate = (
        None
        if backing_out
        else canonical.digest("example", f"mandate {key.public.id}")
    )
    return protocol_statements.sign(
        key, ENVELOPE.hash(), kind, mandate=mandate, suggestion=suggestion
    )


def _recorded(
    agent: str, key: PrivateKey, kind: StatementKind, hour: int
) -> RecordedSignature:
    return RecordedSignature(
        agent=AgentId(agent),
        key=key.public,
        token=_signed(key, kind).token,
        recorded_at=datetime(2026, 12, 26, hour, 0, tzinfo=UTC),
    )


def _receipt(
    outcome: Outcome, *signatures: RecordedSignature, reason: str | None = None
) -> Token:
    receipt = Receipt(
        envelope=ENVELOPE,
        signatures=signatures,
        outcome=outcome,
        reason=reason,
        results=canonical.salted_digest("transactor.results.v1", [], SALT),
        ended_at=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
        previous_entry=canonical.digest("example", "previous entry"),
    )
    return protocol_receipts.issue(receipt, EXCHANGE).token


def _with_action(token: Token, kind: str) -> str:
    """Change what was signed but keep the signature."""
    header, payload, signature = token.split(".")
    data = json.loads(
        base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    )
    changed = canonical.canonical_json(data | {"kind": kind})
    return (
        f"{header}."
        f"{base64.urlsafe_b64encode(changed).rstrip(b'=').decode()}."
        f"{signature}"
    )


def hashes() -> JsonValue:
    values: list[JsonValue] = [
        {},
        {"b": 1, "a": [True, None, "x"]},
        {"text": 'Größe, 尺寸, 📦, "quotes" and \n lines'},
        {"amount": "1350.25", "currency": "EUR"},
    ]
    examples: list[JsonValue] = [
        {
            "kind": "example",
            "value": value,
            "canonical": canonical.canonical_json(value).decode(),
            "sha256": canonical.digest("example", value),
        }
        for value in values
    ]
    return {
        "rule": "sha256(kind + newline + canonical JSON, RFC 8785)",
        "examples": examples,
        "envelope": {
            "value": ENVELOPE.model_dump(mode="json"),
            "kind": "transactor.envelope.v1",
            "sha256": ENVELOPE.hash(),
        },
        "content": {
            "value": CONTENT.model_dump(mode="json"),
            "kind": "transactor.content.v1",
            "sha256": CONTENT.hash(),
        },
    }


def statements() -> JsonValue:
    accepted = _signed(NOVA, StatementKind.ACCEPT).token
    suggestion = canonical.digest("example", "suggested terms")
    valid = [
        _signed(ATLAS, StatementKind.PROPOSE),
        _signed(NOVA, StatementKind.ACCEPT),
        _signed(NOVA, StatementKind.REJECT, suggestion),
        _signed(NOVA, StatementKind.WITHDRAW),
        _signed(ATLAS, StatementKind.COMMIT),
    ]
    keys = {key.public.id: key.public.x for key in (ATLAS, NOVA)}
    return {
        "envelope": ENVELOPE.hash(),
        "valid": [
            {
                "public_key": keys[item.statement.key],
                "key_id": item.statement.key,
                "statement": item.statement.model_dump(mode="json"),
                "token": item.token,
            }
            for item in valid
        ],
        "refused": [
            {
                "why": "signed by another key",
                "public_key": ATLAS.public.x,
                "token": accepted,
            },
            {
                "why": "the kind was changed after signing",
                "public_key": NOVA.public.x,
                "token": _with_action(accepted, "commit"),
            },
            {
                "why": "signed for another purpose",
                "public_key": NOVA.public.x,
                "token": NOVA.sign(
                    _signed(NOVA, StatementKind.ACCEPT).statement,
                    "another-purpose",
                ),
            },
        ],
    }


def receipts() -> JsonValue:
    proposed = _recorded("agt_atlas", ATLAS, StatementKind.PROPOSE, 9)
    accepted = _recorded("agt_nova", NOVA, StatementKind.ACCEPT, 10)
    committed = _recorded("agt_atlas", ATLAS, StatementKind.COMMIT, 11)
    withdrawn = _recorded("agt_nova", NOVA, StatementKind.WITHDRAW, 11)
    return {
        "exchange_public_key": EXCHANGE.public.x,
        "content": CONTENT.model_dump(mode="json"),
        "valid": [
            {
                "outcome": "committed",
                "token": _receipt(
                    Outcome.COMMITTED, proposed, accepted, committed
                ),
            },
            {
                "outcome": "rolled-back",
                "token": _receipt(
                    Outcome.ROLLED_BACK, proposed, accepted, committed
                ),
            },
            {
                "outcome": "cancelled",
                "token": _receipt(
                    Outcome.CANCELLED,
                    proposed,
                    accepted,
                    withdrawn,
                    reason="withdrawn",
                ),
            },
        ],
        "refused": [
            {
                "why": "the seller never accepted",
                "token": _receipt(Outcome.COMMITTED, proposed, committed),
            },
            {
                "why": "the initiator never committed",
                "token": _receipt(Outcome.COMMITTED, proposed, accepted),
            },
            {
                "why": "one key signed for both parties",
                "token": _receipt(
                    Outcome.COMMITTED,
                    proposed,
                    _recorded("agt_nova", ATLAS, StatementKind.ACCEPT, 10),
                    committed,
                ),
            },
        ],
    }


def load_receipt(outcome: str) -> Receipt:
    data = json.loads((FOLDER / "receipts.json").read_text(encoding="utf-8"))
    token = next(
        item["token"] for item in data["valid"] if item["outcome"] == outcome
    )
    return protocol_receipts.verify(Token(token), EXCHANGE.public)


def documents() -> dict[str, str]:
    files = {
        "hashes": hashes(),
        "statements": statements(),
        "receipts": receipts(),
    }
    return {
        f"{name}.json": json.dumps(value, indent=2, ensure_ascii=False) + "\n"
        for name, value in files.items()
    }


if __name__ == "__main__":
    for file, text in documents().items():
        (FOLDER / file).write_text(text, encoding="utf-8")
