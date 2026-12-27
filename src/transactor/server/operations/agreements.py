"""Draft, propose, accept, reject, withdraw and commit."""

from collections.abc import Iterable
from datetime import timedelta

import structlog
from pydantic import ValidationError
from sqlalchemy import Connection, select

from transactor.core import transitions
from transactor.core.deal import Deal
from transactor.core.decisions import Decision, Problem, Refused, WaitsForApproval
from transactor.core.facts import Facts
from transactor.core.ledger import ESCROW, AccountId, Ledger
from transactor.core.links import taken_role
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    Committing,
    Draft,
    Proposed,
    RolledBack,
    Stuck,
    Transaction,
)
from transactor.core.template import DraftRequest, TemplateError, draft_deal
from transactor.protocol.api import (
    CreateTransaction,
    EscrowInfo,
    ReceiptInfo,
    SignTransaction,
    StateName,
    StepInfo,
    TransactionInfo,
    TransactionList,
)
from transactor.protocol.canonical import Digest, canonical_json, digest
from transactor.protocol.envelope import Party, Suggestion
from transactor.protocol.ids import AgentId, TemplateName, TransactionId
from transactor.protocol.keys import InvalidSignatureError
from transactor.protocol.statements import Action, SignedStatement, check
from transactor.protocol.struct import Struct
from transactor.server.exchange import Exchange
from transactor.server.library import Installed
from transactor.server.problems import ProblemError, invalid, not_found, refused
from transactor.server.storage import deals, erasures, facts, history, identity, ledger, requests
from transactor.server.storage.deals import Scope
from transactor.server.storage.tables import receipts, templates

_log = structlog.stdlib.get_logger()


def create(exchange: Exchange, agent: AgentId, wanted: CreateTransaction) -> TransactionInfo:
    """Draft a deal. The same request ID always returns the same draft."""
    body = _hash_body(wanted)
    new = exchange.new_id(TransactionId, "txn")

    def work(connection: Connection) -> TransactionInfo:
        history.check_open(connection)
        first = requests.claim(connection, agent, wanted.request, body, new)
        if first != new:
            return _read(connection, agent, TransactionId(first))
        draft = Draft(_draft(connection, exchange, agent, wanted, new))
        identity.lock_agents(connection, [agent])
        if deals.count_open(connection, agent) >= exchange.open_deals_per_agent:
            raise ProblemError(429, "too-many-open", "You have too many open deals.")
        deals.add(connection, draft, exchange.new_salt())
        return describe(connection, agent, draft)

    return exchange.database.run(work)


def _draft(
    connection: Connection,
    exchange: Exchange,
    agent: AgentId,
    wanted: CreateTransaction,
    transaction: TransactionId,
) -> Deal:
    installed = _newest(connection, exchange, wanted.template, wanted.version)
    template = installed.template
    known = identity.find_agents(connection, {agent, *wanted.others.values()})
    roles = {template.initiator: agent} | dict(wanted.others)
    if template.initiator in wanted.others or roles.keys() != {
        template.initiator,
        *template.others,
    }:
        names = ", ".join(template.others) or "nobody"
        raise invalid(
            f"Whoever creates a {template.name} is its {template.initiator}, so that is you. "
            f"The others must be: {names}."
        )
    if any(member not in known for member in roles.values()):
        raise invalid("One of the agents does not exist.")
    if len(set(roles.values())) != len(roles):
        raise invalid("An agent cannot make a deal with itself.")

    link, lifetime = wanted.link, wanted.expires_after_seconds
    linked = None if link is None else deals.load(connection, link.transaction)
    try:
        terms = template.terms.model_validate_json(canonical_json(wanted.terms))
        deal = draft_deal(
            DraftRequest(
                template=template,
                template_hash=installed.hash,
                terms=terms,
                parties=tuple(
                    Party(role=role, agent=roles[role], principal=known[roles[role]].principal)
                    for role in (template.initiator, *template.others)
                ),
                exchange=exchange.id,
                operator=exchange.operator,
                transaction=transaction,
                salt=exchange.new_salt(),
                now=exchange.clock(),
                expires_after=None if lifetime is None else timedelta(seconds=lifetime),
                link=link,
                linked=linked,
            )
        )
    except ValidationError as error:
        first = error.errors(include_url=False, include_context=False)[0]
        where = ".".join(str(part) for part in first["loc"])
        raise invalid(f"The terms are not valid at {where or 'the top'}: {first['msg']}") from error
    except TemplateError as error:
        raise invalid(f"This deal is not possible: {error}.") from error
    except Exception as error:
        # Templates are written by others. Their mistakes are not a failure of the server.
        _log.exception("a template failed", template=template.name, version=template.version)
        raise invalid("The template cannot handle these terms or this link.") from error
    taken = None if linked is None else taken_role(deal, linked.deal)
    if taken is not None:
        only = f" Only its agents can create this {template.name}."
        raise invalid(
            f"The {taken} must have the same owner as in the linked deal."
            + (only if taken == template.initiator else "")
        )
    return deal


def _newest(
    connection: Connection, exchange: Exchange, name: TemplateName, version: int | None
) -> Installed:
    query = select(templates).where(templates.c.name == name, templates.c.enabled)
    if version is not None:
        query = query.where(templates.c.version == version)
    for row in connection.execute(
        query.order_by(templates.c.version.desc()).with_for_update(read=True)
    ):
        installed = exchange.library.get(name, row.version)
        if installed is not None and installed.hash == row.hash:
            return installed
    raise invalid("There is no such template.")


def sign(
    exchange: Exchange, agent: AgentId, transaction: TransactionId, request: SignTransaction
) -> TransactionInfo:
    """Take one signed step. Sending the same signature again changes nothing."""
    if request.suggestion is not None:
        _hash_body(request.suggestion)

    def work(connection: Connection) -> TransactionInfo:
        state = deals.lock(connection, transaction)
        if state is None or not _can_see(state, agent) or not _is_party(state, agent):
            raise not_found()
        if not isinstance(state, Draft) and any(s.token == request.token for s in state.signatures):
            return describe(connection, agent, state)
        if isinstance(state, Cancelled) and state.reason == Problem.EXPIRED:
            # The late signature was not kept, so a repeated request looks like a new one.
            return describe(connection, agent, state)

        known = facts.load(connection, state, exchange.clock)
        key = known.parties[agent].key
        if key is None:
            raise refused(Problem.WRONG_SIGNATURE)
        try:
            signed = check(request.token, key)
        except InvalidSignatureError as error:
            raise refused(Problem.WRONG_SIGNATURE) from error

        match _decide(state, agent, signed, known, request.suggestion):
            case Refused(problem=problem, detail=detail):
                raise refused(problem, detail)
            case WaitsForApproval():
                envelope = state.deal.envelope.hash()
                identity.ask_approval(connection, agent, transaction, envelope, known.now)
                return describe(connection, agent, state)
            case Decision() as decision:
                new = exchange.recorder.save(
                    connection, state, decision, known.ledger, known.now, by=agent
                )
                if request.suggestion is not None:
                    deals.save_suggestion(connection, transaction, request.suggestion)
                return describe(connection, agent, new)

    return exchange.database.run(work)


def _decide(
    state: Transaction,
    agent: AgentId,
    signed: SignedStatement,
    known: Facts,
    suggestion: Suggestion | None,
) -> Decision[Transaction] | Refused | WaitsForApproval:
    action = signed.statement.action
    if suggestion is not None and action is not Action.REJECT:
        return Refused(Problem.NOT_ALLOWED)
    match action, state:
        case Action.PROPOSE, Draft():
            return transitions.propose(state, agent, signed, known)
        case Action.ACCEPT, Proposed():
            return transitions.accept(state, agent, signed, known)
        case Action.REJECT, Proposed():
            return transitions.reject(state, agent, signed, known, suggestion)
        case Action.WITHDRAW, Proposed() | Accepted():
            return transitions.withdraw(state, agent, signed, known)
        case Action.COMMIT, Accepted():
            return transitions.commit(state, agent, signed, known)
        case _:
            return Refused(Problem.WRONG_STATE)


def discard(exchange: Exchange, agent: AgentId, transaction: TransactionId) -> TransactionInfo:
    """Throw away a draft. Nobody signed it, so no signature is needed."""

    def work(connection: Connection) -> TransactionInfo:
        state = deals.lock(connection, transaction)
        if state is None or not _can_see(state, agent) or not _is_party(state, agent):
            raise not_found()
        if isinstance(state, Cancelled) and not state.signatures:
            return describe(connection, agent, state)
        if not isinstance(state, Draft):
            raise refused(Problem.WRONG_STATE)
        now = exchange.clock()
        decision = transitions.cancel(state, "discarded", now)
        new = exchange.recorder.save(connection, state, decision, Ledger(), now)
        return describe(connection, agent, new)

    return exchange.database.run(work)


def expire_due(exchange: Exchange) -> int:
    """Cancel every open deal whose deadline has passed."""
    due = exchange.database.run(
        lambda connection: deals.open_after_deadline(connection, exchange.clock())
    )
    return cancel_each(exchange, due, Problem.EXPIRED)


def cancel_each(
    exchange: Exchange, found: Iterable[TransactionId], reason: str, *, recovering: bool = False
) -> int:
    """Cancel these deals if they are still open.

    Each one is saved on its own, so that a long list never makes other requests wait.
    """

    def work(connection: Connection, transaction: TransactionId) -> bool:
        state = deals.lock(connection, transaction)
        if not isinstance(state, Draft | Proposed | Accepted):
            return False
        now = exchange.clock()
        decision = transitions.cancel(state, reason, now)
        exchange.recorder.save(connection, state, decision, Ledger(), now, recovering=recovering)
        return True

    return sum(
        exchange.database.run(lambda connection, each=transaction: work(connection, each))
        for transaction in found
    )


def read(exchange: Exchange, agent: AgentId, transaction: TransactionId) -> TransactionInfo:
    return exchange.database.run(lambda connection: _read(connection, agent, transaction))


def can_read(connection: Connection, agent: AgentId, transaction: TransactionId) -> bool:
    state = deals.load(connection, transaction)
    return state is not None and _can_read(connection, agent, state)


def _can_read(connection: Connection, agent: AgentId, state: Transaction) -> bool:
    transaction = state.deal.envelope.transaction
    return _can_see(state, agent) or deals.is_on_show(connection, transaction)


def _read(connection: Connection, agent: AgentId, transaction: TransactionId) -> TransactionInfo:
    state = deals.load(connection, transaction)
    if state is None and erasures.was_party(connection, transaction, agent):
        raise ProblemError(410, "erased", "The exchange has erased what this deal said.")
    if state is None or not _can_read(connection, agent, state):
        raise not_found()
    return describe(connection, agent, state)


def find(
    exchange: Exchange,
    agent: AgentId,
    *,
    scope: Scope,
    initiator: AgentId | None = None,
    states: list[StateName],
    after: int,
    limit: int,
) -> TransactionList:
    def work(connection: Connection) -> TransactionList:
        found = deals.find(
            connection,
            agent,
            scope=scope,
            initiator=initiator,
            states=states,
            after=after,
            limit=limit,
        )
        return TransactionList(
            items=tuple(describe(connection, agent, state) for _, state in found),
            next=found[-1][0] if len(found) == limit else None,
        )

    return exchange.database.run(work)


def receipt(exchange: Exchange, agent: AgentId, transaction: TransactionId) -> ReceiptInfo:
    def work(connection: Connection) -> ReceiptInfo:
        state = deals.load(connection, transaction)
        if state is None or not _is_party(state, agent):
            raise not_found()
        found = connection.execute(
            select(receipts).where(receipts.c.transaction == transaction)
        ).one_or_none()
        if found is None:
            raise not_found()
        return ReceiptInfo(token=found.token, content=state.deal.content, key=found.key)

    return exchange.database.run(work)


def _is_party(state: Transaction, agent: AgentId) -> bool:
    return state.deal.envelope.party(agent) is not None


def _can_see(state: Transaction, agent: AgentId) -> bool:
    """A draft is its author's business, and stays so if it is discarded."""
    if isinstance(state, Draft) or not state.signatures:
        return agent == state.deal.envelope.initiator
    return _is_party(state, agent)


def describe(connection: Connection, agent: AgentId, state: Transaction) -> TransactionInfo:
    envelope = state.deal.envelope
    party = _is_party(state, agent)
    unsigned = (
        isinstance(state, Draft | Proposed) and party and agent not in deals.first_signatures(state)
    )
    return TransactionInfo(
        id=envelope.transaction,
        state=deals.NAMES[type(state)],
        envelope=envelope,
        content=state.deal.content,
        signatures=() if isinstance(state, Draft) else state.signatures,
        reason=str(state.reason) if isinstance(state, Cancelled) else None,
        suggestion=(
            deals.suggestion_for(connection, envelope.transaction)
            if party and isinstance(state, Cancelled)
            else None
        ),
        waiting_for_approval=unsigned and identity.is_waiting(connection, agent, envelope.hash()),
        approved=unsigned and identity.is_approved(connection, agent, envelope.hash()),
        steps=_steps(state) if party else (),
        in_escrow=_in_escrow(connection, state) if party else (),
    )


def _steps(state: Transaction) -> tuple[StepInfo, ...]:
    if not isinstance(state, Committing | Stuck | Committed | RolledBack):
        return ()
    calls = state.deal.plan.calls
    return tuple(
        StepInfo(
            service=calls[result.call].service,
            operation=calls[result.call].operation,
            undo=result.undo,
            done=result.done,
            reference=result.reference,
            reason=result.reason,
        )
        for result in state.results
    )


def _in_escrow(connection: Connection, state: Transaction) -> tuple[EscrowInfo, ...]:
    if not isinstance(state, Committed):
        return ()
    transaction = state.deal.envelope.transaction
    slots = [
        (hold.target, hold.asset)
        for hold in state.deal.plan.holds
        if hold.target == AccountId(owner=transaction, name=ESCROW)
    ]
    found = ledger.load(connection, slots, lock=False)
    return tuple(
        EscrowInfo(issuer=asset.issuer, asset=asset.name, quantity=left)
        for account, asset in slots
        if (left := found.balance(account, asset).total)
    )


def _hash_body(body: Struct) -> Digest:
    try:
        return digest("transactor.request.v1", body)
    except ValueError as error:
        raise invalid(f"This cannot be signed or hashed: {error}.") from error
