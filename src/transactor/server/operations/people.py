"""What a principal does: agents, keys, mandates and approvals."""

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import JsonValue, ValidationError
from sqlalchemy import Connection, Row, delete, insert, select
from sqlalchemy.dialects.postgresql import insert as upsert

from transactor.core.deal import Deal
from transactor.core.decisions import Problem
from transactor.core.mandates import Mandate
from transactor.protocol.amounts import Money
from transactor.protocol.api import (
    AgentInfo,
    ApproveTransaction,
    JoinCode,
    JoinInfo,
    MandateInfo,
    ReplaceKey,
    RequestJoin,
)
from transactor.protocol.canonical import canonical_json
from transactor.protocol.changes import AddAgent, ReplaceLostKey
from transactor.protocol.ids import AgentId, KeyId, MandateId, PrincipalId
from transactor.protocol.key_claims import KeyClaim, check_claim
from transactor.protocol.keys import InvalidSignatureError, PublicKey, Token
from transactor.server.exchange import Exchange
from transactor.server.operations import agreements
from transactor.server.problems import ProblemError, invalid, not_found, refused
from transactor.server.storage import deals, history, identity, log, news
from transactor.server.storage.tables import (
    agents,
    approvals,
    joins,
    logins,
    principals,
    transaction_parties,
    transactions,
)

type Item = Literal["key", "mandate"]

_JOIN_WITHIN = timedelta(minutes=15)
_ON_ONE_PAGE = 100


def request_join(exchange: Exchange, login: str, wanted: RequestJoin) -> JoinInfo:
    """A login asks to belong to someone. Nothing happens until a principal enters its code."""
    if (wanted.key is None) != (wanted.proof is None):
        raise invalid("Send a key together with its proof, or neither.")
    if wanted.key is not None and wanted.proof is not None:
        _check_claim(exchange, login, wanted.key, wanted.proof, signer=wanted.key)
    code = JoinCode(base64.b32encode(exchange.random(10)).decode().lower())

    def work(connection: Connection) -> JoinInfo:
        if connection.execute(select(logins).where(logins.c.subject == login)).first():
            raise ProblemError(409, "exists-already", "This login already belongs to someone.")
        values = {
            "code": code,
            "key": wanted.key,
            "expires_at": exchange.clock() + _JOIN_WITHIN,
        }
        connection.execute(
            upsert(joins)
            .values(login=login, **values)
            .on_conflict_do_update(index_elements=[joins.c.login], set_=values)
        )
        return _join_info(connection.execute(select(joins).where(joins.c.login == login)).one())

    return exchange.database.run(work)


def read_join(exchange: Exchange, code: JoinCode) -> JoinInfo:
    return _join_info(exchange.database.run(lambda connection: _join(connection, exchange, code)))


def register_agent(exchange: Exchange, principal: PrincipalId, wanted: AddAgent) -> AgentInfo:
    agent = exchange.new_id(AgentId, "agt")

    def work(connection: Connection) -> AgentInfo:
        join = _take_join(connection, exchange, wanted.code)
        if join.key is None:
            raise invalid("This code is not from an agent.")
        now = exchange.clock()
        connection.execute(
            insert(agents).values(
                id=agent,
                principal=principal,
                name=wanted.name,
                listed=wanted.listed,
                created_at=now,
            )
        )
        connection.execute(
            insert(logins).values(
                subject=join.login, kind="agent", principal=principal, agent=agent
            )
        )
        _add_key(connection, agent, join.key, now)
        _write_log(connection, now, "key-added", {"agent": agent, "key": join.key.id})
        return AgentInfo(id=agent, principal=principal, name=wanted.name)

    return exchange.database.run(work)


def replace_key(exchange: Exchange, agent: AgentId, wanted: ReplaceKey) -> KeyId:
    """A routine change, signed by the old key. Open deals stay valid."""

    def work(connection: Connection) -> KeyId:
        identity.lock_agents(connection, [agent])
        old = identity.active_key(connection, agent)
        if old is not None and old == wanted.key:
            return old.id
        if old is None:
            raise refused(Problem.WRONG_SIGNATURE)
        login = _login_of(connection, agent)
        try:
            _check_claim(exchange, login, wanted.key, wanted.approval, signer=old)
        except ProblemError as error:
            raise refused(Problem.WRONG_SIGNATURE) from error
        return _change_key(connection, exchange, agent, wanted)

    key = exchange.database.run(work)
    # The agent forgets its old key once we say yes, so no failover may bring that one back.
    exchange.confirm()
    return key


def replace_lost_key(exchange: Exchange, wanted: ReplaceLostKey) -> KeyId:
    """The old key may be in the wrong hands, so everything it signed is cancelled first."""
    agent = wanted.agent

    def check(connection: Connection) -> bool:
        login = _login_of(connection, agent)
        _check_claim(exchange, login, wanted.key, wanted.proof, signer=wanted.key)
        if identity.active_key(connection, agent) == wanted.key:
            return False
        if identity.key_exists(connection, wanted.key):
            raise _key_in_use()
        return True

    def work(connection: Connection) -> KeyId:
        identity.lock_agents(connection, [agent])
        if identity.revoking(connection, agent) or identity.active_key(connection, agent):
            raise ProblemError(409, "changed-meanwhile", "Someone else changed this agent. Retry.")
        return _change_key(connection, exchange, agent, wanted)

    exchange.database.run(history.check_open)
    if not exchange.database.run(check):
        exchange.confirm()  # Maybe that was missing the first time.
        return wanted.key.id
    _revoke(exchange, agent, "key")
    key = exchange.database.run(work)
    exchange.confirm()
    return key


def _change_key(
    connection: Connection, exchange: Exchange, agent: AgentId, wanted: ReplaceKey | ReplaceLostKey
) -> KeyId:
    login = _login_of(connection, agent)
    _check_claim(exchange, login, wanted.key, wanted.proof, signer=wanted.key)
    now = exchange.clock()
    identity.retire_key(connection, agent)
    _add_key(connection, agent, wanted.key, now)
    _write_log(connection, now, "key-replaced", {"agent": agent, "key": wanted.key.id})
    return wanted.key.id


def give_mandate(exchange: Exchange, agent: AgentId, wanted: dict[str, JsonValue]) -> MandateInfo:
    """Replaces the old mandate. What was already used still counts."""
    exchange.database.run(history.check_open)
    finish_revoking(exchange, agent)

    def work(connection: Connection) -> MandateInfo:
        identity.lock_agents(connection, [agent])
        if identity.revoking(connection, agent):
            raise ProblemError(409, "changed-meanwhile", "Someone else changed this agent. Retry.")
        mandate = _new_mandate(connection, exchange, agent, wanted)
        now = exchange.clock()
        identity.retire_mandate(connection, agent)
        identity.add_mandate(connection, mandate, now)
        _write_log(connection, now, "mandate-given", {"agent": agent, "mandate": mandate.hash()})
        return _mandate_info(connection, mandate, now)

    return exchange.database.run(work)


def plan_mandate(exchange: Exchange, agent: AgentId, wanted: dict[str, JsonValue]) -> Mandate:
    """What `give_mandate` would save. Changes nothing."""
    return exchange.database.run(
        lambda connection: _new_mandate(connection, exchange, agent, wanted)
    )


def _new_mandate(
    connection: Connection, exchange: Exchange, agent: AgentId, wanted: dict[str, JsonValue]
) -> Mandate:
    row = identity.find_agents(connection, [agent]).get(agent)
    if row is None:
        raise not_found()
    ours: dict[str, JsonValue] = {
        "id": exchange.new_id(MandateId, "mnd"),
        "agent": agent,
        "principal": row.principal,
        "salt": exchange.new_salt(),
    }
    if ours.keys() & wanted.keys():
        raise invalid("The exchange sets the ID, agent, principal and salt.")
    try:
        return Mandate.model_validate_json(canonical_json(wanted | ours))
    except ValidationError as error:
        first = error.errors(include_url=False, include_context=False)[0]
        where = ".".join(str(part) for part in first["loc"])
        raise invalid(f"The mandate is not valid at {where}: {first['msg']}") from error
    except ValueError as error:
        raise invalid(f"The mandate is not valid: {error}") from error


def find_mandate(exchange: Exchange, agent: AgentId) -> Mandate | None:
    return exchange.database.run(lambda connection: identity.active_mandate(connection, agent))


def read_mandate(exchange: Exchange, agent: AgentId) -> MandateInfo:
    def work(connection: Connection) -> MandateInfo:
        mandate = identity.active_mandate(connection, agent)
        if mandate is None:
            raise not_found()
        return _mandate_info(connection, mandate, exchange.clock())

    return exchange.database.run(work)


def revoke(exchange: Exchange, agent: AgentId, item: Item) -> None:
    _revoke(exchange, agent, item)
    exchange.confirm()


def _revoke(exchange: Exchange, agent: AgentId, item: Item) -> None:
    """Takes effect at once, then cancels what the agent signed but nobody committed yet.

    The first step needs only the agent's own lock, so that nobody can hold it up. After it the
    agent can sign nothing more, and no deal it signed can be committed.
    """

    def work(connection: Connection) -> None:
        identity.lock_agents(connection, [agent])
        if item == "key":
            identity.retire_key(connection, agent)
        else:
            identity.retire_mandate(connection, agent)
        identity.start_revoking(connection, agent, f"{item}-revoked")
        _write_log(connection, exchange.clock(), f"{item}-revoked", {"agent": agent})

    exchange.database.run(work)
    finish_revoking(exchange, agent)


def finish_revoking(exchange: Exchange, agent: AgentId) -> None:
    """Also finishes what a server that stopped halfway left behind.

    No new key or mandate is accepted before this is done, or old deals would become valid again.
    During a recovery it waits: a receipt could still show that such a deal was committed.
    """
    if exchange.database.run(history.mode) is not history.Mode.OPEN:
        return
    reason = exchange.database.run(lambda connection: identity.revoking(connection, agent))
    if reason is None:
        return
    signed = exchange.database.run(lambda connection: deals.signed_and_open(connection, agent))
    agreements.cancel_each(exchange, signed, reason)
    exchange.database.run(lambda connection: identity.stop_revoking(connection, agent))


def approve(exchange: Exchange, principal: PrincipalId, wanted: ApproveTransaction) -> None:
    def work(connection: Connection) -> None:
        _own_agent(connection, principal, wanted.agent)
        deals.lock(connection, wanted.transaction)  # First, as everyone else does.
        identity.lock_agents(connection, [wanted.agent])
        now = exchange.clock()
        known = identity.is_approved(connection, wanted.agent, wanted.envelope)
        if not identity.approve(connection, wanted.agent, wanted.transaction, wanted.envelope, now):
            raise not_found()
        if known:
            return
        body: dict[str, JsonValue] = {"agent": wanted.agent, "envelope": wanted.envelope}
        entry = _write_log(connection, now, "approved", body)
        news.tell(connection, wanted.transaction, entry, only=wanted.agent)

    exchange.database.run(work)


@dataclass(frozen=True, slots=True)
class WaitingDeal:
    """A deal that an agent cannot sign before its owner approves it."""

    agent: AgentId
    name: str
    deal: Deal


def approval_of(waiting: WaitingDeal) -> ApproveTransaction:
    envelope = waiting.deal.envelope
    return ApproveTransaction(
        transaction=envelope.transaction, agent=waiting.agent, envelope=envelope.hash()
    )


def waiting_deals(
    exchange: Exchange, principal: PrincipalId, only: ApproveTransaction | None = None
) -> tuple[WaitingDeal, ...]:
    """Oldest first, and not too many for one page."""
    this_one = (
        ()
        if only is None
        else (
            approvals.c.transaction == only.transaction,
            approvals.c.agent == only.agent,
            approvals.c.envelope == only.envelope,
        )
    )

    def work(connection: Connection) -> tuple[WaitingDeal, ...]:
        rows = connection.execute(
            select(approvals.c.agent, agents.c.name, approvals.c.transaction)
            .join(agents, agents.c.id == approvals.c.agent)
            .join(transactions, transactions.c.id == approvals.c.transaction)
            .join(
                transaction_parties,
                (transaction_parties.c.transaction == approvals.c.transaction)
                & (transaction_parties.c.agent == approvals.c.agent),
            )
            .where(
                agents.c.principal == principal,
                approvals.c.approved_at.is_(None),
                transactions.c.state.in_(["draft", "proposed"]),
                transactions.c.expires_at > exchange.clock(),
                transaction_parties.c.signed.is_(False),
                *this_one,
            )
            .order_by(approvals.c.asked_at)
            .limit(_ON_ONE_PAGE)
        ).all()
        found = ((agent, name, deals.load(connection, deal)) for agent, name, deal in rows)
        return tuple(
            WaitingDeal(agent, name, state.deal)
            for agent, name, state in found
            if state is not None
        )

    return exchange.database.run(work)


def add_stock_system(exchange: Exchange, principal: PrincipalId, code: JoinCode) -> str:
    def work(connection: Connection) -> str:
        join = _take_join(connection, exchange, code)
        if join.key is not None:
            raise invalid("This code is from an agent.")
        connection.execute(
            insert(logins).values(subject=join.login, kind="inventory", principal=principal)
        )
        body: dict[str, JsonValue] = {"principal": principal}
        _write_log(connection, exchange.clock(), "inventory-login-added", body)
        return join.login

    return exchange.database.run(work)


def remove_stock_system(exchange: Exchange, principal: PrincipalId, login: str) -> None:
    def work(connection: Connection) -> None:
        done = connection.execute(
            delete(logins).where(
                logins.c.subject == login,
                logins.c.kind == "inventory",
                logins.c.principal == principal,
            )
        )
        if done.rowcount == 0:
            raise not_found()
        body: dict[str, JsonValue] = {"principal": principal}
        _write_log(connection, exchange.clock(), "inventory-login-removed", body)

    exchange.database.run(work)


def add_principal(exchange: Exchange, login: str, *, operator: bool = False) -> PrincipalId:
    """Only the operator can do this. `operator` adds the operator itself.

    Adding the same login again returns the same principal.
    """
    principal = exchange.operator if operator else exchange.new_id(PrincipalId, "prn")

    def work(connection: Connection) -> PrincipalId:
        known = connection.execute(select(logins).where(logins.c.subject == login)).one_or_none()
        if known is not None and known.kind == "principal":
            return known.principal
        now = exchange.clock()
        connection.execute(insert(principals).values(id=principal, created_at=now))
        connection.execute(
            insert(logins).values(subject=login, kind="principal", principal=principal)
        )
        _write_log(connection, now, "principal-added", {"principal": principal})
        return principal

    return exchange.database.run(work)


def who_is(exchange: Exchange, login: str) -> PrincipalId | None:
    """The principal behind a person's login."""
    query = select(logins.c.principal).where(
        logins.c.subject == login, logins.c.kind == "principal"
    )
    return exchange.database.run(lambda connection: connection.execute(query).scalar_one_or_none())


def read_agent(exchange: Exchange, agent: AgentId) -> AgentInfo:
    def work(connection: Connection) -> AgentInfo:
        row = identity.find_agents(connection, [agent])[agent]
        return AgentInfo(id=agent, principal=row.principal, name=row.name)

    return exchange.database.run(work)


def own_agent(exchange: Exchange, principal: PrincipalId, agent: AgentId) -> None:
    exchange.database.run(lambda connection: _own_agent(connection, principal, agent))


def _own_agent(connection: Connection, principal: PrincipalId, agent: AgentId) -> None:
    row = identity.find_agents(connection, [agent]).get(agent)
    if row is None or row.principal != principal:
        raise not_found()


def _join(connection: Connection, exchange: Exchange, code: JoinCode) -> Row[Any]:
    row = connection.execute(select(joins).where(joins.c.code == code)).one_or_none()
    if row is None or row.expires_at <= exchange.clock():
        raise _code_gone()
    return row


def _take_join(connection: Connection, exchange: Exchange, code: JoinCode) -> Row[Any]:
    """Each code works once."""
    row = _join(connection, exchange, code)
    if connection.execute(delete(joins).where(joins.c.code == code)).rowcount == 0:
        raise _code_gone()
    return row


def _code_gone() -> ProblemError:
    title = "This code was used already, or it has expired. Pressing a button twice is harmless."
    return ProblemError(404, "not-found", title)


def _join_info(row: Row[Any]) -> JoinInfo:
    key: PublicKey | None = row.key
    return JoinInfo(code=row.code, key=None if key is None else key.id, expires_at=row.expires_at)


def _login_of(connection: Connection, agent: AgentId) -> str:
    return connection.execute(select(logins.c.subject).where(logins.c.agent == agent)).scalar_one()


def _key_in_use() -> ProblemError:
    return ProblemError(409, "key-in-use", "This key was used before. Create a new one.")


def _add_key(connection: Connection, agent: AgentId, key: PublicKey, now: datetime) -> None:
    if identity.key_exists(connection, key):
        raise _key_in_use()
    identity.add_key(connection, agent, key, now)


def _check_claim(
    exchange: Exchange, login: str, key: PublicKey, token: Token, *, signer: PublicKey
) -> None:
    try:
        check_claim(token, signer, KeyClaim(exchange=exchange.id, login=login, key=key.id))
    except InvalidSignatureError as error:
        raise invalid(f"The key's proof is not valid: {error}.") from error


def _mandate_info(connection: Connection, mandate: Mandate, now: datetime) -> MandateInfo:
    used = identity.used(connection, mandate, now, but_not=())
    return MandateInfo(
        hash=mandate.hash(),
        mandate=mandate.model_dump(mode="json"),
        used=tuple(Money(amount=used[currency], currency=currency) for currency in sorted(used)),
        period_ends=mandate.period.end(now),
    )


def _write_log(connection: Connection, now: datetime, kind: str, body: dict[str, JsonValue]) -> int:
    """Returns the position of the new entry."""
    head = log.lock_head(connection, recovering=True)
    return log.append(connection, head, now, kind, body).position
