"""Who holds how much of anything countable. Nothing appears or disappears.

New units come from an issuing account and removed units return to it, so for
every asset the balances always add up to what was issued.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from transactor.protocol.amounts import ZERO, Amount
from transactor.protocol.base import Struct
from transactor.protocol.ids import (
    AccountName,
    AssetName,
    PrincipalId,
    TransactionId,
)

MAIN = AccountName("main")
ESCROW = AccountName("escrow")


class AssetId(Struct):
    """One kind of unit.

    The issuer is part of the identity, so a stranger's "credits" are a
    different asset.
    """

    issuer: PrincipalId
    name: AssetName


class AccountId(Struct):
    """Belongs to a principal or, for escrow, to a single transaction."""

    owner: PrincipalId | TransactionId
    name: AccountName


@dataclass(frozen=True, slots=True)
class Issue:
    """Add new units to an account."""

    asset: AssetId
    account: AccountId
    quantity: Amount


@dataclass(frozen=True, slots=True)
class Remove:
    """Take units out of existence. Only from the issuer's own accounts."""

    asset: AssetId
    account: AccountId
    quantity: Amount


@dataclass(frozen=True, slots=True)
class Hold:
    """Reserve units for a deal while it commits."""

    asset: AssetId
    account: AccountId
    quantity: Amount


@dataclass(frozen=True, slots=True)
class Release:
    """Give back reserved units, because the deal was rolled back."""

    asset: AssetId
    account: AccountId
    quantity: Amount


@dataclass(frozen=True, slots=True)
class Transfer:
    """Move reserved units to another account, because the deal committed."""

    asset: AssetId
    source: AccountId
    target: AccountId
    quantity: Amount


type Change = Issue | Remove | Hold | Release | Transfer


class LedgerError(Exception):
    """The change would break a ledger rule. Nothing was changed."""


class NotEnoughError(LedgerError):
    """The account does not have this many units free."""


@dataclass(frozen=True, slots=True)
class Balance:
    """What one account has of one asset.

    Attributes:
        held: The part of the total that is reserved.
    """

    total: Amount = ZERO
    held: Amount = ZERO

    @property
    def available(self) -> Amount:
        """What is not reserved."""
        return self.total - self.held


@dataclass(frozen=True, slots=True)
class Ledger:
    """A snapshot of the accounts a decision needs.

    Attributes:
        balances: By account and asset.
        issued: How many units of each asset exist.
    """

    balances: Mapping[tuple[AccountId, AssetId], Balance] = field(
        default_factory=dict[tuple[AccountId, AssetId], Balance]
    )
    issued: Mapping[AssetId, Amount] = field(
        default_factory=dict[AssetId, Amount]
    )

    def balance(self, account: AccountId, asset: AssetId) -> Balance:
        """The balance of an account, zero if it has none."""
        return self.balances.get((account, asset), Balance())

    def apply(self, changes: Iterable[Change]) -> "Ledger":
        """Apply every change or none of them.

        Returns:
            A new ledger. This one stays as it was.

        Raises:
            NotEnoughError: An account does not have enough free or held units.
            LedgerError: A change breaks another ledger rule.
        """
        balances = dict(self.balances)
        issued = dict(self.issued)

        def get(account: AccountId, asset: AssetId) -> Balance:
            return balances.get((account, asset), Balance())

        for change in changes:
            asset, quantity = change.asset, change.quantity
            if not quantity:
                raise LedgerError("a quantity must be more than zero")
            match change:
                case Issue(account=account):
                    if not isinstance(account.owner, PrincipalId):
                        raise LedgerError(
                            "units can only be issued to a principal"
                        )
                    old = get(account, asset)
                    balances[account, asset] = Balance(
                        old.total + quantity, old.held
                    )
                    issued[asset] = issued.get(asset, ZERO) + quantity
                case Remove(account=account):
                    if account.owner != asset.issuer:
                        raise LedgerError(
                            "an issuer can only remove units from its own"
                            " accounts"
                        )
                    old = get(account, asset)
                    _need(old.available, quantity)
                    balances[account, asset] = Balance(
                        old.total - quantity, old.held
                    )
                    issued[asset] = issued[asset] - quantity
                case Hold(account=account):
                    old = get(account, asset)
                    _need(old.available, quantity)
                    balances[account, asset] = Balance(
                        old.total, old.held + quantity
                    )
                case Release(account=account):
                    old = get(account, asset)
                    _need(old.held, quantity)
                    balances[account, asset] = Balance(
                        old.total, old.held - quantity
                    )
                case Transfer(source=source, target=target):
                    old = get(source, asset)
                    _need(old.held, quantity)
                    balances[source, asset] = Balance(
                        old.total - quantity, old.held - quantity
                    )
                    old = get(target, asset)
                    balances[target, asset] = Balance(
                        old.total + quantity, old.held
                    )
        return Ledger(balances, issued)


def _need(available: Amount, quantity: Amount) -> None:
    if available < quantity:
        raise NotEnoughError("there are not enough units")
