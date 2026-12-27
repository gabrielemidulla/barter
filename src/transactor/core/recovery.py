"""Entering a deal again that its receipt proves, after a backup was restored.

A receipt always wins over what the backup says, because the exchange itself
signed it later.
"""

from collections.abc import Sequence

from transactor.core import transitions
from transactor.core.deal import Deal
from transactor.core.ledger import Change, Hold, Release
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    Committing,
    Draft,
    Ended,
    Proposed,
    RolledBack,
    StepResult,
    Stuck,
    Transaction,
)
from transactor.protocol.receipts import Outcome, Receipt


def ended_as(
    receipt: Receipt, deal: Deal, references: Sequence[str | None]
) -> Ended:
    """The ended state that a receipt proves.

    Args:
        receipt: The receipt of the deal.
        deal: The deal that the receipt is about.
        references: What the services call each step, as far as they still say.
    """
    match receipt.outcome:
        case Outcome.CANCELLED:
            return Cancelled(
                deal, receipt.signatures, receipt.reason or "", receipt.ended_at
            )
        case Outcome.ROLLED_BACK:
            return RolledBack(deal, receipt.signatures, (), receipt.ended_at)
        case Outcome.COMMITTED:
            by_operator = {result.effect for result in receipt.operator_results}
            results = tuple(
                StepResult(
                    call=call,
                    undo=False,
                    done=True,
                    reference=reference,
                    by_operator=call in by_operator,
                )
                for call, reference in enumerate(references)
            )
            return Committed(
                deal, receipt.signatures, results, receipt.ended_at
            )


def missing_changes(
    before: Transaction | None, after: Ended
) -> tuple[Change, ...]:
    """The ledger changes from the backup's state to the real one.

    Args:
        before: The deal as the backup has it, or None if it does not.
        after: The deal as the receipt says it ended.

    Raises:
        ValueError: Both cannot be true.
    """
    holds = tuple(
        Hold(h.asset, h.source, h.quantity) for h in after.deal.plan.moves
    )
    match before, after:
        case None | Draft() | Proposed() | Accepted(), Committed():
            return (*holds, *transitions.transfers(after.deal))
        case Committing() | Stuck(), Committed():
            return transitions.transfers(after.deal)
        case Committing() | Stuck(), RolledBack():
            return tuple(Release(h.asset, h.account, h.quantity) for h in holds)
        case (
            None | Draft() | Proposed() | Accepted(),
            Cancelled() | RolledBack(),
        ):
            return ()
        case _:
            raise ValueError(
                "the receipt and the database say that it ended differently"
            )
