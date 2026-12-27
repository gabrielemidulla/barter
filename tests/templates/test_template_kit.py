"""The kit passes our own templates, and notices the mistakes that a developer can make."""

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import timedelta

import pytest

from transactor.core.template import Call, Effect, Hold, Request
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.ids import Currency, RoleName
from transactor.simulation import examples
from transactor.simulation.template_kit import START, Example, problems, try_out
from transactor.templates.purchase_order import (
    CHARGE,
    HOUR,
    PAYMENTS,
    SHIP,
    OrderTerms,
    PurchaseOrder,
    Refund,
    RefundTerms,
)


@pytest.mark.parametrize("example", examples.ALL, ids=lambda example: str(example.template.name))
def test_every_template_that_comes_with_it(example: Example) -> None:
    assert problems(example) == []


def test_it_tries_every_step() -> None:
    names = [trial.name for trial in try_out(examples.PURCHASE_ORDER)]
    assert "The mandate of the buyer is too small" in names
    assert "Another deal takes the 50 sensor first" in names
    assert "Step 2 (fulfilment ship) fails" in names
    assert "The last step fails, and undoing step 1 loses its answer" in names
    assert "The deadline passes before the commit" in names


def found(template: PurchaseOrder | Refund) -> str:
    example = examples.REFUND if isinstance(template, Refund) else examples.PURCHASE_ORDER
    return "\n".join(problems(replace(example, template=template)))


def test_a_template_that_uses_chance() -> None:
    numbers = itertools.count(1)

    class Moody(PurchaseOrder):
        def effects(self, request: Request[OrderTerms]) -> Sequence[Effect]:
            first, *others = super().effects(request)
            assert isinstance(first, Hold)
            return [replace(first, quantity=Amount(next(numbers))), *others]

    assert "two different deals" in found(Moody())


def test_a_template_that_forgets_a_commitment() -> None:
    class Silent(PurchaseOrder):
        def commitments(self, request: Request[OrderTerms]) -> Mapping[RoleName, Sequence[Money]]:
            del request
            return {}

    assert "moves more EUR than any role commits" in found(Silent())


def test_a_template_that_never_waits() -> None:
    class Hasty(PurchaseOrder):
        def effects(self, request: Request[OrderTerms]) -> Sequence[Effect]:
            effects = super().effects(request)
            return [
                replace(e, wait_at_most=timedelta(0)) if isinstance(e, Call) else e for e in effects
            ]

    assert "The example can be drafted: TemplateError" in found(Hasty())


def test_a_refund_that_does_not_say_what_it_moves() -> None:
    class Endless(Refund):
        def effects(self, request: Request[RefundTerms]) -> Sequence[Effect]:
            del request
            return [Call(PAYMENTS, CHARGE, {}, moves=[], wait_at_most=HOUR, final=True)]

    text = found(Endless())
    assert "repeated without end" in text
    assert "payments charge does not say what it moves" in text


def test_a_refund_that_ignores_a_missing_reference() -> None:
    class Careless(Refund):
        def effects(self, request: Request[RefundTerms]) -> Sequence[Effect]:
            assert request.original is not None
            reference = request.original.results[0].reference
            money = Money(amount=request.terms.amount, currency=Currency("EUR"))
            call = Call(PAYMENTS, CHARGE, {"payment": reference}, moves=[money], wait_at_most=HOUR)
            return [call]

    assert "is sent with an empty value" in found(Careless())


def test_a_template_that_the_server_would_refuse() -> None:
    class Uneven(PurchaseOrder):
        expires_after = timedelta(milliseconds=1500)

    assert "The example can be drafted: TemplateError" in found(Uneven())


def test_work_whose_deadline_has_passed() -> None:
    terms = examples.PAID_WORK.terms.model_copy(update={"deadline": START})
    assert "already passed" in problems(replace(examples.PAID_WORK, terms=terms))[0]


def test_an_example_whose_first_deal_does_not_fit() -> None:
    wrong = replace(examples.REFUND, after=examples.LISTING)
    assert "TemplateError" in problems(wrong)[0]


def test_an_order_without_a_listing() -> None:
    terms = examples.PURCHASE_ORDER.terms
    assert problems(Example(PurchaseOrder(), terms, moves_nothing=(SHIP,))) == []
