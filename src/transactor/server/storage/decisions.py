"""The one place where a decision is saved.

The new state, the ledger changes, the log entry, the receipt and the worker's job are
written together. No other code changes a deal.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import Connection, insert, text

from transactor.core.decisions import Decision
from transactor.core.ledger import Change, Ledger
from transactor.core.receipts import receipt_for
from transactor.core.states import (
    Cancelled,
    Committed,
    Draft,
    RolledBack,
    Transaction,
)
from transactor.protocol.canonical import Salt, digest
from transactor.protocol.keys import PrivateKey
from transactor.protocol.receipts import issue
from transactor.server.storage import deals, ledger, log
from transactor.server.storage.tables import receipts


@dataclass(frozen=True, slots=True)
class Recorder:
    key: PrivateKey
    """Signs the receipts."""
    new_salt: Callable[[], Salt]
    simulated: bool = False

    def save[S: Transaction](
        self,
        connection: Connection,
        before: Transaction,
        decision: Decision[S],
        accounts: Ledger,
        now: datetime,
    ) -> S:
        ledger.save(connection, accounts, accounts.apply(decision.ledger))
        if decision.replaced is not None:
            deals.save(connection, decision.replaced)
        deals.save(connection, decision.state)
        transaction = decision.state.deal.envelope.transaction
        if decision.start_worker:
            deals.add_job(connection, transaction, now)
            connection.execute(text("SELECT pg_notify('jobs', '')"))
        elif isinstance(decision.state, Committed | RolledBack):
            deals.remove_job(connection, transaction)

        # From here on everyone else waits for the log, so nothing slow may follow.
        head = log.lock_head(connection)
        if decision.replaced is not None:
            known = len(_tokens(decision.replaced))
            head = self._log(connection, head, decision.replaced, known=known, changes=(), now=now)
        known = len(_tokens(before))
        self._log(connection, head, decision.state, known=known, changes=decision.ledger, now=now)
        return decision.state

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
        salt = self.new_salt()
        if changes:
            body["movements"] = ledger.hash_changes(changes, salt)
        if isinstance(state, Committed | Cancelled | RolledBack):
            body["receipt"] = self._issue_receipt(connection, head, state)
        head = log.append(connection, head, now, "transaction", body)
        if changes:
            ledger.save_movements(connection, head.position, now, changes, salt)
        return head

    def _issue_receipt(
        self, connection: Connection, head: log.Head, state: Committed | Cancelled | RolledBack
    ) -> str:
        transaction = state.deal.envelope.transaction
        receipt = receipt_for(
            state,
            previous_entry=head.hash,
            results_salt=deals.results_salt(connection, transaction),
            simulated=self.simulated,
        )
        token = issue(receipt, self.key).token
        connection.execute(
            insert(receipts).values(transaction=transaction, token=token, key=self.key.public)
        )
        return digest("transactor.receipt.v1", str(token))


def _tokens(state: Transaction) -> tuple[str, ...]:
    if isinstance(state, Draft):
        return ()
    return tuple(str(signature.token) for signature in state.signatures)
