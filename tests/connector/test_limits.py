"""How much of a limit the model sees as left."""

import pytest

from tests.helpers import NOW
from transactor.connector.views import limits
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.api import MandateInfo
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import Currency


@pytest.mark.parametrize(
    ("used", "left"),
    [
        ((), "2000"),
        ((("0.5", "EUR"), ("70", "USD")), "1999.5"),
        ((("2000", "EUR"),), "0"),
        # The owner has lowered the limit after the agent signed more.
        ((("2500", "EUR"),), "0"),
    ],
)
def test_what_is_left_of_a_limit(
    used: tuple[tuple[str, str], ...], left: str
) -> None:
    info = MandateInfo(
        hash=Digest("0" * 64),
        mandate={
            "templates": ["purchase-order"],
            "counterparties": None,
            "limits": [
                {"currency": "EUR", "per_deal": "500", "per_period": "2000"}
            ],
            "period": "month",
            "expires_at": "2027-10-01T00:00:00Z",
        },
        used=tuple(
            Money(amount=Amount(much), currency=Currency(what))
            for much, what in used
        ),
        period_ends=NOW,
    )
    [limit] = limits.describe(info).limits
    assert str(limit.left_this_period) == left
