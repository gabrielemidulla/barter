"""Turns a deal that has ended into the receipt that every party keeps."""

from typing import assert_never

from transactor.core.states import Cancelled, Committed, Ended, RolledBack
from transactor.protocol.canonical import Digest, Salt, salted_digest
from transactor.protocol.receipts import OperatorResult, Outcome, Receipt


def receipt_for(
    state: Ended, *, previous_entry: Digest, results_salt: Salt, simulated: bool = False
) -> Receipt:
    """Raises ValueError for a draft that nobody signed, because there is nothing to prove."""
    match state:
        case Committed():
            outcome, reason, results = Outcome.COMMITTED, None, state.results
        case RolledBack():
            outcome, reason, results = Outcome.ROLLED_BACK, None, state.results
        case Cancelled():
            outcome, reason, results = Outcome.CANCELLED, str(state.reason), ()
        case _:
            assert_never(state)
    if not state.signatures:
        raise ValueError("nobody signed this deal")
    return Receipt(
        envelope=state.deal.envelope,
        signatures=state.signatures,
        outcome=outcome,
        reason=reason,
        results=salted_digest(
            "transactor.results.v1",
            [result.model_dump(mode="json") for result in results],
            results_salt,
        ),
        operator_results=tuple(
            OperatorResult(effect=result.call, undo=result.undo, done=result.done)
            for result in results
            if result.by_operator
        ),
        ended_at=state.ended_at,
        previous_entry=previous_entry,
        simulated=simulated,
    )
