"""When what a deal said can be deleted."""

from datetime import datetime, timedelta

from transactor.core.states import Committed, Ended


def refundable_until(state: Ended) -> datetime | None:
    """A refund needs the terms and the payment reference.

    None means it never stops.
    """
    deal = state.deal
    if not isinstance(state, Committed) or deal.reversed_by is None:
        return state.ended_at
    if deal.refund_seconds is None:
        return None
    return state.ended_at + timedelta(seconds=deal.refund_seconds)
