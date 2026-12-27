import pytest

from transactor.core.ledger import (
    MAIN,
    AccountId,
    AssetId,
    Balance,
    Hold,
    Issue,
    Ledger,
    LedgerError,
    NotEnoughError,
    Remove,
    Transfer,
)
from transactor.protocol.amounts import Amount
from transactor.protocol.ids import AssetName, PrincipalId, TransactionId

NOVA, ATLAS = PrincipalId("prn_nova"), PrincipalId("prn_atlas")
STOCK = AssetId(issuer=NOVA, name=AssetName("sensor"))
SHELF, OTHER = (
    AccountId(owner=NOVA, name=MAIN),
    AccountId(owner=ATLAS, name=MAIN),
)
TEN = Amount(10)


def test_held_units_cannot_be_removed() -> None:
    ledger = Ledger().apply(
        [Issue(STOCK, SHELF, TEN), Hold(STOCK, SHELF, Amount(4))]
    )
    with pytest.raises(NotEnoughError):
        ledger.apply([Remove(STOCK, SHELF, Amount(7))])
    assert ledger.apply([Remove(STOCK, SHELF, Amount(6))]).balance(
        SHELF, STOCK
    ).total == Amount(4)


def test_an_issuer_cannot_take_units_from_others() -> None:
    ledger = Ledger().apply(
        [
            Issue(STOCK, SHELF, TEN),
            Hold(STOCK, SHELF, TEN),
            Transfer(STOCK, SHELF, OTHER, TEN),
        ]
    )
    with pytest.raises(LedgerError, match="own accounts"):
        ledger.apply([Remove(STOCK, OTHER, TEN)])


def test_the_same_name_from_another_issuer_is_another_asset() -> None:
    fake = AssetId(issuer=ATLAS, name=STOCK.name)
    ledger = Ledger().apply([Issue(fake, SHELF, TEN)])
    assert ledger.balance(SHELF, STOCK) == Balance()


def test_all_changes_or_none() -> None:
    ledger = Ledger().apply([Issue(STOCK, SHELF, TEN)])
    with pytest.raises(NotEnoughError):
        ledger.apply([Hold(STOCK, SHELF, TEN), Hold(STOCK, SHELF, Amount(1))])
    assert ledger.balance(SHELF, STOCK).available == TEN


def test_zero_and_escrow_issues_are_refused() -> None:
    with pytest.raises(LedgerError):
        Ledger().apply([Issue(STOCK, SHELF, Amount(0))])
    escrow = AccountId(owner=TransactionId("txn_1"), name=MAIN)
    with pytest.raises(LedgerError):
        Ledger().apply([Issue(STOCK, escrow, TEN)])
