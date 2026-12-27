"""A receipt is refused when its claims do not follow.

What it claims must follow from its signatures.
"""

import pytest

from tests.vectors import generate
from tests.vectors.generate import CONTENT, EXCHANGE
from transactor.protocol import receipts
from transactor.protocol.canonical import Digest
from transactor.protocol.keys import InvalidSignatureError
from transactor.protocol.receipts import Outcome, Receipt


@pytest.fixture
def receipt() -> Receipt:
    return generate.load_receipt("committed")


def refused(receipt: Receipt, message: str) -> None:
    with pytest.raises(InvalidSignatureError, match=message):
        receipts.verify(
            receipts.issue(receipt, EXCHANGE).token, EXCHANGE.public
        )


def test_other_content(receipt: Receipt) -> None:
    other = CONTENT.model_copy(update={"terms": {"quantity": "5000"}})
    with pytest.raises(InvalidSignatureError, match="content"):
        receipts.verify(
            receipts.issue(receipt, EXCHANGE).token, EXCHANGE.public, other
        )


def test_signatures_from_another_deal(receipt: Receipt) -> None:
    envelope = receipt.envelope.model_copy(update={"content": Digest("0" * 64)})
    refused(receipt.model_copy(update={"envelope": envelope}), "another deal")


def test_a_deadline_that_had_passed(receipt: Receipt) -> None:
    late = [
        s.model_copy(update={"recorded_at": receipt.envelope.expires_at})
        for s in receipt.signatures
    ]
    refused(
        receipt.model_copy(update={"signatures": tuple(late)}),
        "after the deadline",
    )


def test_a_deal_nobody_proposed(receipt: Receipt) -> None:
    refused(
        receipt.model_copy(update={"signatures": receipt.signatures[1:]}),
        "did not propose",
    )


def test_a_withdrawn_deal_shown_as_committed(receipt: Receipt) -> None:
    withdrawal = generate.load_receipt("cancelled").signatures[-1]
    signatures = (*receipt.signatures, withdrawal)
    refused(receipt.model_copy(update={"signatures": signatures}), "backed out")
    assert receipt.outcome is Outcome.COMMITTED
