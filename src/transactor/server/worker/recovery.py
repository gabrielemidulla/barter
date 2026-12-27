"""Asks the outside services what a restored database no longer knows."""

from collections.abc import Container, Mapping
from dataclasses import dataclass

from transactor.core import effects
from transactor.core.deal import Deal
from transactor.core.effects import Done, Failed, NotFound, Unknown
from transactor.core.states import (
    Accepted,
    Committing,
    Draft,
    Proposed,
    StepResult,
    Transaction,
)
from transactor.protocol.api import TransactionInfo
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import ServiceName, TransactionId
from transactor.protocol.receipts import Outcome
from transactor.server.exchange import Exchange
from transactor.server.operations import effects as operations_effects
from transactor.server.operations import recovery
from transactor.server.operations.recovery import Entered, Proof, Sent
from transactor.server.storage import deals
from transactor.server.worker.adapters import Adapter, OutsideCall


@dataclass(frozen=True, slots=True)
class Finding:
    """Something that an operator has to look into before the exchange opens.

    If the deal is still open here, it is cancelled. A service may have done
    something for it already, so it must not start from the beginning.
    """

    transaction: TransactionId
    text: str

    def __str__(self) -> str:
        return f"{self.transaction}: {self.text}"


type Adapters = Mapping[ServiceName, Adapter]


def enter_receipts(
    exchange: Exchange, adapters: Adapters, *, without_units: bool = False
) -> dict[TransactionId, Entered]:
    """Put back every deal that a handed-in receipt proves, oldest first."""
    proofs: dict[TransactionId, Proof] = {}
    for receipt in recovery.waiting_receipts(exchange):
        try:
            proof = recovery.read_proof(exchange, receipt)
        except ValueError as error:
            recovery.put_aside(exchange, recovery.deal_of(receipt), str(error))
            continue
        proofs[proof.receipt.envelope.transaction] = proof
    return {
        proof.receipt.envelope.transaction: recovery.enter(
            exchange,
            proof,
            _references(proof, adapters),
            without_units=without_units,
        )
        for proof in sorted(proofs.values(), key=recovery.ended_at)
    }


def _references(proof: Proof, adapters: Adapters) -> list[str | None]:
    """A receipt has no payment IDs, but a refund needs them.

    The services still know.
    """
    if proof.receipt.outcome is not Outcome.COMMITTED:
        return []
    found: list[str | None] = []
    for state in _every_step(proof.deal):
        adapter = adapters.get(effects.planned_call(state).service)
        answer = (
            None
            if adapter is None
            else adapter.look_up(OutsideCall.for_step(state))
        )
        found.append(answer.reference if isinstance(answer, Done) else None)
    return found


def _every_step(deal: Deal) -> list[Committing]:
    """The deal as it was just before each of its calls."""
    results = [
        StepResult(call=n, undo=False, done=True)
        for n in range(len(deal.plan.calls))
    ]
    return [
        Committing(deal, signatures=(), results=tuple(results[:n]))
        for n in range(len(results))
    ]


def catch_up(
    exchange: Exchange, adapters: Adapters, proven: Container[TransactionId]
) -> list[Finding]:
    """Bring committing deals up to where the services are.

    `proven` are deals whose receipt is here but not entered. Only the receipt
    can end those.
    """
    findings: list[Finding] = []
    committing = exchange.database.run(
        lambda c: deals.ids_with_state(c, "committing")
    )
    for transaction in committing:
        if transaction not in proven:
            findings += _catch_up(exchange, transaction, adapters)
    return findings


def ask_services(
    exchange: Exchange,
    adapters: Adapters,
    unfinished: Mapping[Sent, TransactionInfo],
    proven: Container[TransactionId],
) -> list[Finding]:
    """Find calls that no commit explains.

    Any open deal can have been committed after the backup, also one that was
    only a draft then.
    """
    findings: list[Finding] = []
    unexplained: dict[Digest, tuple[Deal, str]] = {}
    is_open = exchange.database.run(
        lambda c: deals.ids_with_state(c, "draft", "proposed", "accepted")
    )
    for transaction in is_open:
        state = _load(exchange, transaction)
        if isinstance(state, Draft | Proposed | Accepted):
            unexplained[state.deal.envelope.hash()] = state.deal, ""
    for (transaction, agent), item in unfinished.items():
        if _is_settled(exchange, transaction):
            continue
        try:
            deal = recovery.read_deal(exchange, item.envelope, item.content)
        except ValueError as error:
            text = (
                f"cannot be looked up, because {error}. {agent} handed it in."
            )
            findings.append(Finding(transaction, text))
            continue
        # Two agents can say different things about one deal. Then both are
        # looked up.
        unexplained.setdefault(
            item.envelope.hash(), (deal, f" {agent} handed it in.")
        )
    for deal, source in unexplained.values():
        if deal.envelope.transaction not in proven:
            findings += _look_for_calls(deal, source, adapters)
    return findings


def _load(exchange: Exchange, transaction: TransactionId) -> Transaction | None:
    return exchange.database.run(
        lambda connection: deals.load(connection, transaction)
    )


def _is_settled(exchange: Exchange, transaction: TransactionId) -> bool:
    """Its commit is known here, or it has ended."""
    return exchange.database.run(
        lambda connection: deals.is_binding_or_ended(connection, transaction)
    )


def _catch_up(
    exchange: Exchange, transaction: TransactionId, adapters: Adapters
) -> list[Finding]:
    """Save every step that the services say was done.

    The worker does the rest later.
    """
    while isinstance(state := _load(exchange, transaction), Committing):
        service = effects.planned_call(state).service
        adapter = adapters.get(service)
        if adapter is None:
            return [
                Finding(
                    transaction, f"this command is not connected to {service}."
                )
            ]
        if not adapter.service.can_look_up:
            # It may have been sent. Nobody but a person can tell, so the deal
            # becomes stuck.
            operations_effects.record_found(
                exchange,
                transaction,
                effects.current_step(state),
                Unknown(),
                adapter.service,
            )
            break
        answer = adapter.look_up(OutsideCall.for_step(state))
        if not isinstance(answer, Done | Failed):
            if not isinstance(answer, NotFound):
                text = (
                    f"{service} does not say yet what became of its call. Try"
                    " again later."
                )
                return [Finding(transaction, text)]
            break
        step = effects.current_step(state)
        if not operations_effects.record_found(
            exchange, transaction, step, answer, adapter.service
        ):
            break
    return []


def _look_for_calls(
    deal: Deal, source: str, adapters: Adapters
) -> list[Finding]:
    """The database knows no commit, so nothing should have happened outside."""
    transaction = deal.envelope.transaction
    findings: list[Finding] = []
    for state in _every_step(deal):
        planned, call = effects.planned_call(state), OutsideCall.for_step(state)
        where = f"{planned.service} {planned.operation}, repeat key {call.key}"
        adapter = adapters.get(planned.service)
        if adapter is None or not adapter.service.can_look_up:
            findings.append(
                Finding(
                    transaction, f"find out yourself about {where}.{source}"
                )
            )
            continue
        match adapter.look_up(call):
            case NotFound() | Failed():
                pass
            case Done(reference=reference):
                text = (
                    f"{where} was done, reference {reference}, but nobody has"
                    " handed in a receipt. Undo it at the service. The deal"
                    f" will be cancelled.{source}"
                )
                findings.append(Finding(transaction, text))
            case _:
                findings.append(
                    Finding(
                        transaction, f"no clear answer about {where}.{source}"
                    )
                )
    return findings


@dataclass(frozen=True, slots=True)
class Report:
    """What a run of the recovery did, and what is left for the operator.

    Attributes:
        entered: How many deals were put back in this run.
        without_units: Put back, but their units were not moved.
        problems: Deals that were not put back, and why.
        looked_at: The unfinished deals that were looked up.
    """

    entered: int
    without_units: tuple[TransactionId, ...]
    problems: tuple[tuple[TransactionId, str], ...]
    findings: tuple[Finding, ...]
    looked_at: frozenset[Sent]

    @property
    def is_done(self) -> bool:
        """Whether nothing is left for the operator to look into."""
        return not self.problems and not self.findings

    def __str__(self) -> str:
        lines = [f"{self.entered} deals were put back just now."]
        if self.without_units:
            lines += [
                "",
                "Put back, but their units are lost and were not moved:",
            ]
            lines += [f"  {transaction}" for transaction in self.without_units]
        if self.problems:
            lines += ["", "Not put back:"]
            lines += [
                f"  {transaction}: {reason}"
                for transaction, reason in self.problems
            ]
        if self.findings:
            lines += [
                "",
                "Look into these:",
                *(f"  {finding}" for finding in self.findings),
            ]
        return "\n".join(lines)


def go_on(
    exchange: Exchange,
    adapters: Adapters,
    *,
    last: bool = False,
    without_units: bool = False,
) -> Report:
    """Everything that needs no person. Safe to repeat.

    `last`: no more receipts will come. Only then may deals end here without
    one, because the parties could already hold a receipt. `without_units`: also
    put back deals whose units are lost, without moving any.
    """
    recovery.check_started(exchange)
    entered = enter_receipts(exchange, adapters, without_units=without_units)
    proven = {
        recovery.deal_of(receipt)
        for receipt in recovery.waiting_receipts(exchange)
    }
    unfinished = recovery.unfinished(exchange)
    findings = ask_services(exchange, adapters, unfinished, proven)
    if last:
        findings += catch_up(exchange, adapters, proven)
    return Report(
        entered=sum(
            each in (Entered.BACK, Entered.WITHOUT_UNITS)
            for each in entered.values()
        ),
        without_units=tuple(
            d for d, each in entered.items() if each is Entered.WITHOUT_UNITS
        ),
        problems=tuple(recovery.problems(exchange)),
        findings=tuple(findings),
        looked_at=frozenset(unfinished),
    )


def finish(exchange: Exchange, report: Report) -> None:
    """The operator has seen the report."""
    left_out = [
        deal for deal, reason in report.problems if reason != recovery.NOT_TRIED
    ]
    recovery.finish(
        exchange,
        left_out=left_out,
        looked_at=report.looked_at,
        never_commit=[
            *left_out,
            *(each.transaction for each in report.findings),
        ],
    )
