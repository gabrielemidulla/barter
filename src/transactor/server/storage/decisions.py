"""The one place where a decision is saved.

The new state, the ledger changes, the log entry, the receipt and the worker's
job are written together. No other code changes a deal.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import Connection, insert

from transactor.core import effects, receipts
from transactor.core.decisions import Decision
from transactor.core.ledger import Change, Ledger
from transactor.core.states import (
    Cancelled,
    Committed,
    Committing,
    Draft,
    Ended,
    RolledBack,
    Stuck,
    Transaction,
)
from transactor.protocol import canonical
from transactor.protocol import receipts as protocol_receipts
from transactor.protocol.api import ReceiptInfo
from transactor.protocol.canonical import Salt
from transactor.protocol.ids import AgentId, TransactionId
from transactor.protocol.keys import PrivateKey
from transactor.server.storage import deals, jobs, ledger, log, news, tables


@dataclass(frozen=True, slots=True)
class Recorder:
    """Saves decisions of the core.

    Attributes:
        key: Signs the receipts.
    """

    key: PrivateKey
    new_salt: Callable[[], Salt]
    simulated: bool = False

    def save[S: Transaction](
        self,
        connection: Connection,
        before: Transaction,
        decision: Decision[S],
        accounts: Ledger,
        now: datetime,
        *,
        by: AgentId | None = None,
        recovering: bool = False,
    ) -> S:
        """Save one decision. Locks the end of the log.

        Args:
            connection: An open database transaction. The caller holds the
                locks on the deal and on what the decision depends on.
            before: The deal as it was.
            decision: What the core decided.
            accounts: The accounts as loaded, before the decision.
            now: The time of the decision.
            by: The party that made this decision. Everyone else hears about it.
            recovering: Allow this while the exchange is being recovered.

        Returns:
            The new state of the deal.

        Raises:
            ClosedError: The exchange takes no changes.
        """
        ledger.save(connection, accounts, accounts.apply(decision.ledger))
        if decision.replaced is not None:
            deals.save(connection, decision.replaced)
        deals.save(connection, decision.state)
        transaction = _id(decision.state)
        if decision.start_worker and isinstance(decision.state, Committing):
            jobs.add(
                connection,
                transaction,
                effects.planned_call(decision.state).service,
                now,
            )
        elif isinstance(decision.state, Stuck):
            jobs.pause(connection, transaction)
        elif isinstance(decision.state, Committed | RolledBack):
            jobs.remove(connection, transaction)

        # From here on everyone else waits for the log, so nothing slow may
        # follow.
        head = log.lock_head(connection, recovering=recovering)
        if decision.replaced is not None:
            known = len(_tokens(decision.replaced))
            head = self._log(
                connection,
                head,
                decision.replaced,
                known=known,
                changes=(),
                now=now,
            )
            news.tell(
                connection, _id(decision.replaced), head.position, but_not=by
            )
        known = len(_tokens(before))
        end = self._log(
            connection,
            head,
            decision.state,
            known=known,
            changes=decision.ledger,
            now=now,
        )
        # A draft that is thrown away has no entry, and is nobody else's
        # business.
        if end != head and type(before) is not type(decision.state):
            news.tell(connection, transaction, end.position, but_not=by)
        return decision.state

    def restore(
        self,
        connection: Connection,
        before: Transaction | None,
        state: Ended,
        *,
        proof: ReceiptInfo,
        accounts: Ledger,
        changes: tuple[Change, ...],
        now: datetime,
    ) -> None:
        """Enter how a deal ended that a restored database does not know.

        Its receipt stays.
        """
        envelope = state.deal.envelope
        transaction = envelope.transaction
        ledger.save(connection, accounts, accounts.apply(changes))
        if before is None:
            deals.add(connection, Draft(state.deal), self.new_salt())
        deals.save(connection, state)
        jobs.remove(connection, transaction)
        connection.execute(
            insert(tables.receipts).values(
                transaction=transaction, token=proof.token, key=proof.key
            )
        )
        salt = self.new_salt()
        body: dict[str, JsonValue] = {
            "transaction": transaction,
            "state": deals.NAMES[type(state)],
            "envelope": envelope.hash(),
            "proposal": envelope.model_dump(mode="json"),
            "signatures": [
                str(signature.token) for signature in state.signatures
            ],
            "receipt": canonical.digest(
                "transactor.receipt.v1", str(proof.token)
            ),
        }
        if changes:
            body["movements"] = ledger.hash_changes(changes, salt)
        head = log.lock_head(connection, recovering=True)
        head = log.append(connection, head, now, "transaction-restored", body)
        if changes:
            ledger.save_movements(
                connection,
                head.position,
                now,
                changes,
                salt=salt,
                transaction=transaction,
            )
        news.tell(connection, transaction, head.position)

    def _log(
        self,
        connection: Connection,
        head: log.Head,
        state: Transaction,
        *,
        known: int,
        changes: tuple[Change, ...],
        now: datetime,
    ) -> log.Head:
        """Drafts that nobody signed leave no trace in the permanent log.

        `known` is how many signatures the log already has.
        """
        tokens = _tokens(state)
        if not tokens:
            return head
        envelope = state.deal.envelope
        body: dict[str, JsonValue] = {
            "transaction": envelope.transaction,
            "state": deals.NAMES[type(state)],
            "envelope": envelope.hash(),
        }
        if known == 0:
            body["proposal"] = envelope.model_dump(mode="json")
        if new := tokens[known:]:
            body["signatures"] = list(new)
        if isinstance(state, Cancelled):
            body["reason"] = str(state.reason)
        if (
            isinstance(state, Committing | Stuck | Committed | RolledBack)
            and state.deal.plan.calls
        ):
            # What the service wrote is readable, so it stays out of the log.
            body["steps"] = [
                r.model_dump(mode="json", exclude={"reference", "reason"})
                for r in state.results
            ]
            body["started"] = (
                isinstance(state, Committing) and state.started_at is not None
            )
        salt = self.new_salt()
        if changes:
            body["movements"] = ledger.hash_changes(changes, salt)
        if isinstance(state, Committed | Cancelled | RolledBack):
            body["receipt"] = self._issue_receipt(connection, head, state)
        head = log.append(connection, head, now, "transaction", body)
        if changes:
            ledger.save_movements(
                connection,
                head.position,
                now,
                changes,
                salt=salt,
                transaction=envelope.transaction,
            )
        return head

    def _issue_receipt(
        self,
        connection: Connection,
        head: log.Head,
        state: Committed | Cancelled | RolledBack,
    ) -> str:
        transaction = state.deal.envelope.transaction
        receipt = receipts.receipt_for(
            state,
            previous_entry=head.hash,
            results_salt=deals.results_salt(connection, transaction),
            simulated=self.simulated,
        )
        token = protocol_receipts.issue(receipt, self.key).token
        connection.execute(
            insert(tables.receipts).values(
                transaction=transaction, token=token, key=self.key.public
            )
        )
        return canonical.digest("transactor.receipt.v1", str(token))


def _id(state: Transaction) -> TransactionId:
    return state.deal.envelope.transaction


def _tokens(state: Transaction) -> tuple[str, ...]:
    if isinstance(state, Draft):
        return ()
    return tuple(str(signature.token) for signature in state.signatures)
