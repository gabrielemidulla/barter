"""How the owner's limits look to the model.

This is what it may agree to, and how much of that is left.
"""

from pydantic import BaseModel, Field, TypeAdapter

from transactor.protocol import base
from transactor.protocol.amounts import ZERO, Amount
from transactor.protocol.api import MandateInfo
from transactor.protocol.ids import AnyAsset


class _Limit(BaseModel):
    """As the owner has set it."""

    asset: AnyAsset = Field(
        description="A currency such as EUR, or name@issuer for other things."
    )
    per_deal: Amount
    per_period: Amount
    approval_above: Amount | None = Field(
        default=None,
        description="Your owner has to approve a deal that counts for more.",
    )


class LimitView(_Limit):
    """A limit and how much of it is used."""

    used_this_period: Amount
    left_this_period: Amount


class Allowed(BaseModel):
    """What your owner lets you agree to. Only your owner can change it."""

    kinds_of_deal: list[str]
    only_with_owners: list[str] | None = Field(description="Null means anyone.")
    limits: list[LimitView] = Field(
        description=(
            "For each asset: the most that one deal and all deals of one"
            " period can count for."
        )
    )
    period: str
    next_period_starts: str
    all_of_this_ends: str
    what_counts: str = (
        "What you give away or are paid, also in offers that are still"
        " open. A cancelled deal stops counting, a refund changes nothing."
        " What has no limit here is not allowed."
    )
    if_it_does_not_fit: str = (
        "Tell your owner, who can change this. Do not split a purchase to stay"
        " below a limit."
    )


_LIMITS = TypeAdapter(list[_Limit])


def describe(info: MandateInfo) -> Allowed:
    """The mandate and its use, as the model sees it."""
    mandate = info.mandate
    used = {each.asset: each.amount for each in info.used}
    return Allowed.model_validate(
        {
            "kinds_of_deal": mandate["templates"],
            "only_with_owners": mandate["counterparties"],
            "limits": [
                _with_use(limit, used.get(limit.asset, ZERO))
                for limit in _LIMITS.validate_python(mandate["limits"])
            ],
            "period": mandate["period"],
            "next_period_starts": base.write_time(info.period_ends),
            "all_of_this_ends": mandate["expires_at"],
        }
    )


def _with_use(limit: _Limit, used: Amount) -> LimitView:
    # More can be used than allowed, if the owner has lowered the limit since.
    left = limit.per_period - used if used < limit.per_period else ZERO
    return LimitView(
        **limit.model_dump(), used_this_period=used, left_this_period=left
    )
