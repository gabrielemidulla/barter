"""One example of each kind of deal that comes with the framework.

The template tests use them.
"""

from datetime import timedelta

from barter.protocol.amounts import Amount, Money
from barter.protocol.ids import AssetId, AssetName, Currency
from barter.simulation.template_check.checker import START, Example
from barter.templates.listing import (
    CloseListing,
    CloseTerms,
    Listing,
    ListingTerms,
)
from barter.templates.paid_work import (
    PaidWork,
    PaymentTerms,
    ReclaimPayment,
    ReleasePayment,
    WorkTerms,
)
from barter.templates.purchase_order import (
    SHIP,
    OrderTerms,
    PurchaseOrder,
    Refund,
    RefundTerms,
)
from barter.templates.trade import Trade, TradeTerms, Units

_PRICE = Money(amount=Amount("27"), currency=Currency("EUR"))
_SENSOR = AssetName("sensor")
_CREDITS = AssetId("credits@prn_operator")
_SHARE = AssetId("share@prn_operator")
_DEADLINE = START + timedelta(days=14)

LISTING = Example(
    Listing(),
    ListingTerms(
        description="A sensor for heat.", item=_SENSOR, unit_price=_PRICE
    ),
)
CLOSE_LISTING = Example(CloseListing(), CloseTerms(), after=LISTING)
PURCHASE_ORDER = Example(
    PurchaseOrder(),
    OrderTerms(item=_SENSOR, quantity=Amount("50"), unit_price=_PRICE),
    after=LISTING,
    moves_nothing=(SHIP,),
)
REFUND = Example(
    Refund(),
    RefundTerms(quantity=Amount("20"), amount=Amount("540")),
    after=PURCHASE_ORDER,
    later=timedelta(days=10),
)
PAID_WORK = Example(
    PaidWork(),
    WorkTerms(
        task="Translate the manual into Italian",
        credits=Amount("300"),
        deadline=_DEADLINE,
    ),
)
RELEASE_PAYMENT = Example(
    ReleasePayment(), PaymentTerms(credits=Amount("300")), after=PAID_WORK
)
RECLAIM_PAYMENT = Example(
    ReclaimPayment(),
    PaymentTerms(credits=Amount("300")),
    after=PAID_WORK,
    later=timedelta(days=15),
)

TRADE = Example(
    Trade(),
    TradeTerms(
        proposer_gives=(Units(asset=_CREDITS, quantity=Amount("10")),),
        partner_gives=(Units(asset=_SHARE, quantity=Amount("0.5")),),
    ),
)

ALL = (
    TRADE,
    LISTING,
    CLOSE_LISTING,
    PURCHASE_ORDER,
    REFUND,
    PAID_WORK,
    RELEASE_PAYMENT,
    RECLAIM_PAYMENT,
)
