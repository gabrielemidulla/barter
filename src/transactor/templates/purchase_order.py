"""Buy something in stock, and give all or part of it back.

The order and its refund share this file, so the hash of each covers both.
"""

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import override

from transactor.core.template import (
    Account,
    Action,
    Asset,
    AtLeast,
    Call,
    Move,
    Request,
    Template,
    TemplateError,
    Terms,
)
from transactor.protocol import canonical
from transactor.protocol.amounts import Amount, Money
from transactor.protocol.envelope import LinkKind
from transactor.protocol.ids import (
    AccountName,
    AssetName,
    Currency,
    Name,
    RoleName,
    ServiceName,
    TemplateName,
)

BUYER, SELLER = RoleName("buyer"), RoleName("seller")
SPENT, SOLD = AccountName("spent"), AccountName("sold")
PAYMENTS, FULFILMENT = ServiceName("payments"), ServiceName("fulfilment")
CHARGE, REFUND, SHIP = Name("charge"), Name("refund"), Name("ship")
HOUR = timedelta(hours=1)


def budget(currency: Currency) -> Asset:
    """What a buyer allows itself to spend.

    One for each currency, so they never mix.
    """
    return Asset(BUYER, AssetName(f"budget-{currency.lower()}"))


class OrderTerms(Terms):
    """What is bought, how much of it, and at what price."""

    item: AssetName
    """What the seller calls it in its stock.

    A listing of the seller shows the name.
    """
    quantity: Amount
    unit_price: Money
    """What the buyer pays for one unit."""

    @property
    def total(self) -> Money:
        """The price of all units."""
        return self.unit_price.times(self.quantity)


class PurchaseOrder(Template[OrderTerms]):
    """Buys from a seller's stock: charges the buyer, then ships."""

    name = TemplateName("purchase-order")
    version = 1
    about = (
        "Buy something from a seller's stock. The buyer creates it, alone or as"
        " an answer to a listing. At the commit the buyer is charged, and then"
        " the seller's goods are shipped. If shipping fails, the charge is"
        " taken back. Later, the seller can give back all or a part of it with"
        " a refund."
    )
    initiator = BUYER
    others = (SELLER,)
    services = (PAYMENTS, FULFILMENT)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)
    reversed_by = TemplateName("refund")
    refund_period = timedelta(days=30)

    @property
    @override
    def terms(self) -> type[OrderTerms]:
        return OrderTerms

    @override
    def commitments(
        self, request: Request[OrderTerms]
    ) -> Mapping[RoleName, Sequence[Money]]:
        total = request.terms.total
        return {BUYER: [total], SELLER: [total]}

    @override
    def conditions(self, request: Request[OrderTerms]) -> Sequence[AtLeast]:
        return [
            AtLeast(
                SELLER,
                Asset(SELLER, request.terms.item),
                request.terms.quantity,
            )
        ]

    @override
    def actions(self, request: Request[OrderTerms]) -> Sequence[Action]:
        terms, total = request.terms, request.terms.total
        buyer, seller = (
            request.parties[BUYER].principal,
            request.parties[SELLER].principal,
        )
        stock = Asset(SELLER, terms.item)
        return [
            Move(
                budget(total.currency),
                total.amount,
                Account(BUYER),
                to=Account(BUYER, SPENT),
            ),
            Move(
                stock, terms.quantity, Account(SELLER), to=Account(SELLER, SOLD)
            ),
            Call(
                service=PAYMENTS,
                operation=CHARGE,
                request={
                    "from": buyer,
                    "to": seller,
                    "amount": str(total.amount),
                    "currency": total.currency,
                },
                amounts=[total],
                wait_at_most=HOUR,
            ),
            Call(
                service=FULFILMENT,
                operation=SHIP,
                request={
                    "from": seller,
                    "to": buyer,
                    "item": terms.item,
                    "quantity": str(terms.quantity),
                },
                amounts=[],
                wait_at_most=HOUR,
                final=True,
            ),
        ]


class RefundTerms(Terms):
    """The item and the currency are those of the order.

    Either amount can be zero.
    """

    quantity: Amount
    """How many units go back into the seller's stock.

    Zero if the buyer keeps them.
    """
    amount: Amount
    """What the buyer gets back in total. Zero if only goods go back."""


class Refund(Template[RefundTerms]):
    """The seller proposes it, because the seller gives the money back."""

    name = TemplateName("refund")
    version = 1
    about = (
        "Give back all or a part of a purchase-order. Only the seller of that"
        " order can create it, and the buyer accepts. The buyer gets the money"
        " at the commit. Returned units then count as the seller's stock again,"
        " wherever they are: nothing ships them. Several refunds are possible,"
        " up to what the order moved."
    )
    continues = LinkKind.REVERSES
    initiator = SELLER
    others = (BUYER,)
    services = (PAYMENTS,)
    expires_after = timedelta(hours=24)
    expires_at_most = timedelta(days=7)

    @property
    @override
    def terms(self) -> type[RefundTerms]:
        return RefundTerms

    @override
    def actions(self, request: Request[RefundTerms]) -> Sequence[Action]:
        if request.original is None:
            raise TemplateError("a refund needs the order it is for")
        terms = request.terms
        order = OrderTerms.model_validate_json(
            canonical.canonical_json(dict(request.original.terms))
        )
        money = Money(amount=terms.amount, currency=order.unit_price.currency)
        stock = Asset(SELLER, order.item)

        actions: list[Action] = []
        if terms.quantity:
            actions.append(
                Move(
                    stock,
                    terms.quantity,
                    Account(SELLER, SOLD),
                    to=Account(SELLER),
                )
            )
        if terms.amount:
            payment = request.original.results[0].reference
            if payment is None:
                raise TemplateError(
                    "the payment has no reference, so it must be refunded by"
                    " hand"
                )
            actions.insert(
                0,
                Move(
                    budget(money.currency),
                    money.amount,
                    Account(BUYER, SPENT),
                    Account(BUYER),
                ),
            )
            actions.append(
                Call(
                    service=PAYMENTS,
                    operation=REFUND,
                    request={
                        "payment": payment,
                        "amount": str(money.amount),
                        "currency": money.currency,
                    },
                    amounts=[money],
                    wait_at_most=HOUR,
                    final=True,
                )
            )
        if not actions:
            raise TemplateError("a refund must give something back")
        return actions
