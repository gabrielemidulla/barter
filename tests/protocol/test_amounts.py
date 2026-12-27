from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
import pytest

from transactor.protocol.amounts import Amount, Money
from transactor.protocol.ids import Currency

amounts = st.decimals(min_value=0, max_value=10**12, places=6).map(Amount)


@pytest.mark.parametrize("text", ["0", "27", "0.5", "1350.25", "9" * 30])
def test_shortest_form_is_accepted(text: str) -> None:
    assert str(Amount.parse(text)) == text


@pytest.mark.parametrize(
    "text",
    [
        "27.00",
        "27.",
        ".5",
        "027",
        "+27",
        "-1",
        "2.7e1",
        "NaN",
        "Infinity",
        "",
        " 1",
        "1\n",
        "9" * 31,
    ],
)
def test_every_other_form_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="amount"):
        Amount.parse(text)


@given(amounts)
def test_writing_and_reading_changes_nothing(amount: Amount) -> None:
    assert Amount.parse(str(amount)) == amount


@given(amounts, amounts)
def test_adding_and_subtracting_is_exact(a: Amount, b: Amount) -> None:
    assert (a + b) - b == a


def test_large_sums_do_not_round() -> None:
    assert (
        str(Amount("9" * 30) + Amount("0.000000000000000001"))
        == "9" * 30 + ".000000000000000001"
    )


def test_never_below_zero() -> None:
    with pytest.raises(ValueError, match="zero or more"):
        _ = Amount(1) - Amount(2)


@pytest.mark.parametrize("value", [27, 27.0, Decimal(27), "27.0", True, None])
def test_messages_carry_amounts_as_strings(value: object) -> None:
    with pytest.raises(ValidationError):
        Money.model_validate({"amount": value, "currency": "EUR"})


def test_a_number_that_is_too_long_is_refused() -> None:
    with pytest.raises(ValueError, match="amount"):
        Amount.parse("9" * 31)


def test_total_with_too_many_digits_is_refused() -> None:
    price = Money(
        amount=Amount("0.000000000000000001"), currency=Currency("EUR")
    )
    with pytest.raises(ValidationError):
        price.times(Amount("0.1"))
