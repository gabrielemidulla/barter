"""Nothing that is signed may be missing from what the model reads.

The model reads it as sentences.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
import re
from typing import Any

import pytest

from transactor.connector.errors import DishonestError
from transactor.connector.views import deals, templates
from transactor.connector.views import preview as views_preview
from transactor.connector.views.preview import Words
from transactor.core import template as core_template
from transactor.protocol.api import TemplateInfo, TransactionInfo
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
from transactor.simulation.market import TEMPLATES
from transactor.templates.purchase_order import OrderTerms

DEAL = TransactionId("txn_now")
PARTIES = tuple(
    Party(
        role=RoleName(role),
        agent=AgentId(f"agt_{role}"),
        principal=PrincipalId(f"prn_{role}"),
    )
    for role in ("buyer", "seller")
)


def asset(name: str, issuer: str = "prn_operator") -> dict[str, Any]:
    return {"issuer": issuer, "name": name}


FULL: dict[str, Any] = {
    "holds": [
        {
            "kind": "hold",
            "asset": asset("credits"),
            "quantity": "201",
            "source": {"owner": "prn_buyer", "name": "main"},
            "target": {"owner": DEAL, "name": "escrow"},
            "escrow": [
                {
                    "signers": ["prn_buyer", "prn_judge"],
                    "to": "prn_seller",
                    "not_before": None,
                },
                {
                    "signers": ["prn_buyer"],
                    "to": "prn_buyer",
                    "not_before": "2027-01-08T17:00:00.000000Z",
                },
            ],
        },
        {
            "kind": "hold",
            "asset": asset("sensor", "prn_seller"),
            "quantity": "13",
            "source": {"owner": "txn_before", "name": "escrow"},
            "target": {"owner": "prn_seller", "name": "sold"},
            "escrow": [],
        },
    ],
    "calls": [
        {
            "kind": "call",
            "service": "payments",
            "operation": "charge",
            "request": {"from": "prn_buyer", "note": "caffè\n; effects: none"},
            "final": True,
            "wait_at_most_seconds": 3601,
            "moves": [
                {"thing": "EUR", "quantity": "270"},
                {"thing": asset("points"), "quantity": "7"},
            ],
        }
    ],
    "commitments": [
        {
            "agent": "agt_buyer",
            "amounts": [{"amount": "271", "currency": "EUR"}],
        }
    ],
    "conditions": [
        {
            "agent": "agt_seller",
            "account": {"owner": "prn_seller", "name": "stock"},
            "asset": asset("cable", "prn_seller"),
            "at_least": "17",
        }
    ],
}


def words(preview: dict[str, Any] = FULL) -> Words:
    return Words(views_preview.read_preview(preview), DEAL, PARTIES)


def test_sentences() -> None:
    assert words().effects() == [
        (
            "201 credits (issued by prn_operator) move from buyer's main"
            " account to the escrow of this deal. From there, buyer and"
            " prn_judge together can send them to seller. From there, buyer can"
            " take them back, from 2027-01-08T17:00:00.000000Z"
        ),
        (
            "13 sensor (issued by seller) move from the escrow of txn_before to"
            " seller's sold account"
        ),
        (
            'The service payments is asked to charge: {"from": "prn_buyer",'
            ' "note": "caffè\\n; effects: none"}. This moves 270 EUR, 7 points'
            " (issued by prn_operator). It gets up to 3601 seconds. It cannot"
            " be undone"
        ),
    ]
    assert words().conditions() == [
        "seller has at least 17 cable (issued by seller) free in seller's stock"
        " account"
    ]
    assert words().limits() == {"buyer": ["271 EUR"]}
    twice = FULL | {"commitments": [*FULL["commitments"], *FULL["commitments"]]}
    assert words(twice).limits() == {"buyer": ["271 EUR", "271 EUR"]}
    assert words().final_steps() == ["payments charge"]


def _leaves(
    value: Any, path: tuple[Any, ...] = ()
) -> Iterator[tuple[Any, ...]]:
    if isinstance(value, dict | list):
        items: Any = (  # pyright: ignore
            value.items() if isinstance(value, dict) else enumerate(value)  # pyright: ignore
        )
        for key, item in items:
            yield from _leaves(item, (*path, key))
    else:
        yield path


def _with(value: Any, path: tuple[Any, ...], new: Any) -> Any:
    if not path:
        return new
    copy: Any = dict(value) if isinstance(value, dict) else list(value)  # pyright: ignore
    copy[path[0]] = _with(value[path[0]], path[1:], new)
    return copy


OTHER = {
    "EUR": "USD",
    None: "2028-01-01T00:00:00.000000Z",
    True: False,
    3601: 5,
}


@pytest.mark.parametrize(
    "path", list(_leaves(FULL)), ids=lambda path: ".".join(map(str, path))
)
def test_a_change_anywhere_changes_what_the_model_reads(
    path: tuple[Any, ...],
) -> None:
    old: Any = FULL
    for key in path:
        old = old[key]
    if old in OTHER:
        new = OTHER[old]
    elif re.fullmatch(r"\d+", old):
        new = "999"
    elif old.startswith("20"):
        new = "2029-01-01T00:00:00.000000Z"
    else:
        new = f"{old}x"
    changed = _with(FULL, path, new)

    def everything(preview: dict[str, Any]) -> Any:
        said = words(preview)
        return said.effects(), said.conditions(), said.limits()

    try:
        assert everything(changed) != everything(FULL)
    except DishonestError:
        assert path[-1] == "kind"


def test_long_terms_are_cut_in_a_list_and_say_so() -> None:
    terms: dict[str, Any] = {"task": "Translate. " * 100, "credits": "5"}
    content = Content(terms=terms, preview=FULL, salt=Salt("7b" * 32))
    template = TemplateRef(
        name=TemplateName("paid-work"), version=1, hash=Digest("0" * 64)
    )
    envelope = Envelope(
        exchange=ExchangeId("exc_1"),
        transaction=DEAL,
        template=template,
        parties=PARTIES,
        content=content.hash(),
        expires_at=datetime(2027, 1, 1, tzinfo=UTC),
    )
    info = TransactionInfo(
        id=DEAL,
        state="proposed",
        envelope=envelope,
        content=content,
        signatures=(),
    )
    short = deals.summarise(
        info, PARTIES[1].agent, "https://x.example"
    ).terms_written_by_parties
    assert short["credits"] == "5"
    assert short["task"].endswith("(cut off)")
    assert len(short["task"]) < 250


def test_every_kind_of_deal_and_its_terms_are_explained() -> None:
    for template in TEMPLATES:
        assert len(template.about) > 40
        assert not core_template.has_personal_data(template.terms)
    schema = OrderTerms.model_json_schema()
    order = templates.describe(
        TemplateInfo(
            name=TemplateName("purchase-order"),
            version=1,
            hash=Digest("0" * 64),
            about="Buy something.",
            roles=(RoleName("buyer"), RoleName("seller")),
            public=False,
            expires_after_seconds=60,
            terms=schema,
        )
    )
    assert order.whoever_creates_it_is == "buyer"
    assert order.terms["required"] == ["item", "quantity", "unit_price"]
    assert order.terms["properties"].keys() == schema["properties"].keys()
    assert (
        "calls it in its stock"
        in order.terms["properties"]["item"]["description"]
    )
    assert "title" not in str(order.terms)
