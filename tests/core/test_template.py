"""Mistakes in a template are found when a deal is drafted.

That is before anyone signs.
"""

from collections.abc import Sequence
from datetime import timedelta

import pytest

from tests import helpers
from tests.helpers import (
    BUDGET,
    BUYER,
    EUR,
    SELLER,
    SENSOR,
    Agent,
    Exchange,
    OrderTerms,
    PurchaseOrder,
)
from transactor.core import template
from transactor.core.template import (
    Account,
    Action,
    Asset,
    Call,
    Escrow,
    Move,
    OriginalEscrow,
    Request,
    TemplateError,
    Unlock,
)
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.ids import AccountName, Name, RoleName, ServiceName

ONE = Amount(1)
STOCK = Asset(SELLER, SENSOR)
SPARE = AccountName("spare")
GOOD = Move(STOCK, ONE, Account(SELLER), Account(SELLER, SPARE))


def call(*, final: bool) -> Call:
    return Call(
        service=ServiceName("payments"),
        operation=Name("charge"),
        request={},
        amounts=[Money(amount=ONE, currency=EUR)],
        wait_at_most=timedelta(hours=1),
        final=final,
    )


@pytest.mark.parametrize(
    ("actions", "message"),
    [
        ([call(final=False), GOOD], "before every call"),
        ([call(final=True), call(final=False)], "only the last"),
        (
            [
                Move(
                    STOCK,
                    ONE,
                    Account(SELLER),
                    Escrow((Unlock((BUYER,), to=SELLER),)),
                ),
                Move(
                    STOCK,
                    ONE,
                    Account(SELLER, SPARE),
                    Escrow((Unlock((SELLER,), to=SELLER),)),
                ),
            ],
            "only once",
        ),
        (
            [Move(STOCK, Amount(0), Account(SELLER), Account(BUYER))],
            "more than zero",
        ),
        (
            [Move(STOCK, ONE, Account(SELLER), Account(SELLER))],
            "another account",
        ),
        ([Move(STOCK, ONE, Account(SELLER), Escrow(()))], "at least one rule"),
        ([Move(STOCK, ONE, OriginalEscrow(), Account(SELLER))], "linked deal"),
        (
            [Move(STOCK, ONE, Account(RoleName("bank")), Account(SELLER))],
            "does not sign",
        ),
        (
            [Move(STOCK, ONE, Account(SELLER), Account(RoleName("bank")))],
            "no role called bank",
        ),
        (
            [
                Move(
                    Asset(RoleName("bank"), BUDGET),
                    ONE,
                    Account(BUYER),
                    Account(SELLER),
                )
            ],
            "no role",
        ),
    ],
)
def test_mistakes_in_effects(
    exchange: Exchange,
    atlas: Agent,
    nova: Agent,
    actions: list[Action],
    message: str,
) -> None:
    class Wrong(PurchaseOrder):
        def actions(self, request: Request[OrderTerms]) -> Sequence[Action]:
            del request
            return actions

    with pytest.raises(TemplateError, match=message):
        exchange.draft(Wrong(), helpers.order(), atlas, nova)


@pytest.mark.parametrize(
    "lifetime", [timedelta(0), timedelta(days=8), timedelta(seconds=-1)]
)
def test_the_deadline_stays_within_the_template(
    exchange: Exchange, atlas: Agent, nova: Agent, lifetime: timedelta
) -> None:
    with pytest.raises(TemplateError, match="deadline"):
        exchange.draft(
            PurchaseOrder(),
            helpers.order(),
            atlas,
            nova,
            expires_after=lifetime,
        )


def test_the_hash_covers_declaration_source_and_addresses() -> None:
    class Slower(PurchaseOrder):
        expires_after = timedelta(hours=48)

    home = {ServiceName("payments"): "https://pay.example"}
    hashes = {
        template.template_hash(PurchaseOrder(), "source", home),
        template.template_hash(PurchaseOrder(), "changed source", home),
        template.template_hash(
            PurchaseOrder(),
            "source",
            {ServiceName("payments"): "https://other.example"},
        ),
        template.template_hash(Slower(), "source", home),
    }
    assert len(hashes) == 4
    assert template.template_hash(PurchaseOrder(), "source", home) in hashes


def test_money_that_moves_must_be_committed_by_someone(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    class Forgetful(PurchaseOrder):
        def commitments(
            self, request: Request[OrderTerms]
        ) -> dict[RoleName, list[Money]]:
            del request
            return {}

    with pytest.raises(TemplateError, match="commits"):
        exchange.draft(Forgetful(), helpers.order(), atlas, nova)


@pytest.mark.parametrize(
    ("quantity", "price"), [("0.000000000000000001", "0.1"), ("9" * 30, "10")]
)
def test_terms_that_make_an_impossible_number(
    exchange: Exchange, atlas: Agent, nova: Agent, quantity: str, price: str
) -> None:
    with pytest.raises(TemplateError, match="do not work"):
        exchange.draft(
            PurchaseOrder(), helpers.order(quantity, price), atlas, nova
        )
