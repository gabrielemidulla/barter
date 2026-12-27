"""What a principal does: agents, keys, mandates and approvals."""

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import JsonValue, ValidationError
from sqlalchemy import Connection, Row, delete, insert, select
from sqlalchemy.dialects.postgresql import insert as upsert

from barter.core.deal import Deal
from barter.core.decisions import Problem
from barter.core.mandates import Mandate
from barter.protocol import canonical, key_claims
from barter.protocol.amounts import Quantity
from barter.protocol.api import (
    AgentInfo,
    ApproveTransaction,
    JoinCode,
    JoinInfo,
    MandateInfo,
    ReplaceKey,
    RequestJoin,
)
from barter.protocol.changes import AddAgent, ReplaceLostKey
from barter.protocol.ids import (
    AgentId,
    KeyId,
    MandateId,
    PrincipalId,
    TransactionId,
)
from barter.protocol.key_claims import KeyClaim
from barter.protocol.keys import InvalidSignatureError, PublicKey, Token
from barter.server import errors
from barter.server.errors import ProblemError
from barter.server.exchange import Exchange
from barter.server.operations import agreements
from barter.server.storage import (
    deals,
    identity,
    log,
    news,
    recovery_mode,
    tables,
)

type Item = Literal["key", "mandate"]

_JOIN_WITHIN = timedelta(minutes=15)
_ON_ONE_PAGE = 100


def request_join(
    exchange: Exchange, login: str, wanted: RequestJoin
) -> JoinInfo:
    """A login asks to belong to someone.

    Nothing happens until a principal enters its code.
    """
    if (wanted.key is None) != (wanted.proof is None):
        raise errors.invalid("Send a key together with its proof, or neither.")
    if wanted.key is not None and wanted.proof is not None:
        _check_claim(
            exchange, login, wanted.key, wanted.proof, signer=wanted.key
        )
    code = JoinCode(base64.b32encode(exchange.random(10)).decode().lower())

    def work(connection: Connection) -> JoinInfo:
        if connection.execute(
            select(tables.logins).where(tables.logins.c.subject == login)
        ).first():
            raise ProblemError(
                409, "exists-already", "This login already belongs to someone."
            )
        values = {
            "code": code,
            "key": wanted.key,
            "expires_at": exchange.clock() + _JOIN_WITHIN,
        }
        connection.execute(
            upsert(tables.joins)
            .values(login=login, **values)
            .on_conflict_do_update(
                index_elements=[tables.joins.c.login], set_=values
            )
        )
        return _join_info(
            connection.execute(
                select(tables.joins).where(tables.joins.c.login == login)
            ).one()
        )

    return exchange.database.run(work)


def read_join(exchange: Exchange, code: JoinCode) -> JoinInfo:
    """The request to join that has this code.

    Raises:
        ProblemError: The code was used or has expired.
    """
    return _join_info(
        exchange.database.run(
            lambda connection: _join(connection, exchange, code)
        )
    )


def register_agent(
    exchange: Exchange, principal: PrincipalId, wanted: AddAgent
) -> AgentInfo:
    """Turn an agent's join code into an agent of this principal.

    Raises:
        ProblemError: The code is gone or not an agent's, or the key was
            used before.
    """
    agent = exchange.new_id(AgentId, "agt")

    def work(connection: Connection) -> AgentInfo:
        join = _take_join(connection, exchange, wanted.code)
        if join.key is None:
            raise errors.invalid("This code is not from an agent.")
        now = exchange.clock()
        connection.execute(
            insert(tables.agents).values(
                id=agent,
                principal=principal,
                name=wanted.name,
                listed=wanted.listed,
                created_at=now,
            )
        )
        connection.execute(
            insert(tables.logins).values(
                subject=join.login,
                kind="agent",
                principal=principal,
                agent=agent,
            )
        )
        _add_key(connection, agent, join.key, now)
        _write_log(
            connection, now, "key-added", {"agent": agent, "key": join.key.id}
        )
        return AgentInfo(id=agent, principal=principal, name=wanted.name)

    return exchange.database.run(work)


def replace_key(
    exchange: Exchange, agent: AgentId, wanted: ReplaceKey
) -> KeyId:
    """A routine change, signed by the old key. Open deals stay valid."""

    def work(connection: Connection) -> KeyId:
        identity.lock_agents(connection, [agent])
        old = identity.active_key(connection, agent)
        if old is not None and old == wanted.key:
            return old.id
        if old is None:
            raise errors.refused(Problem.WRONG_SIGNATURE)
        login = _login_of(connection, agent)
        try:
            _check_claim(
                exchange, login, wanted.key, wanted.approval, signer=old
            )
        except ProblemError as error:
            raise errors.refused(Problem.WRONG_SIGNATURE) from error
        return _change_key(connection, exchange, agent, wanted)

    key = exchange.database.run(work)
    # The agent forgets its old key once we say yes, so no failover may bring
    # that one back.
    exchange.confirm()
    return key


def replace_lost_key(exchange: Exchange, wanted: ReplaceLostKey) -> KeyId:
    """Give the agent a new key that its old one did not sign.

    The old key may be in the wrong hands, so everything it signed is cancelled
    first.
    """
    agent = wanted.agent

    def check(connection: Connection) -> bool:
        login = _login_of(connection, agent)
        _check_claim(
            exchange, login, wanted.key, wanted.proof, signer=wanted.key
        )
        if identity.active_key(connection, agent) == wanted.key:
            return False
        if identity.key_exists(connection, wanted.key):
            raise _key_in_use()
        return True

    def work(connection: Connection) -> KeyId:
        identity.lock_agents(connection, [agent])
        if identity.revoking(connection, agent) or identity.active_key(
            connection, agent
        ):
            raise ProblemError(
                409,
                "changed-meanwhile",
                "Someone else changed this agent. Retry.",
            )
        return _change_key(connection, exchange, agent, wanted)

    exchange.database.run(recovery_mode.check_open)
    if not exchange.database.run(check):
        exchange.confirm()  # Maybe that was missing the first time.
        return wanted.key.id
    _revoke(exchange, agent, "key")
    key = exchange.database.run(work)
    exchange.confirm()
    return key


def _change_key(
    connection: Connection,
    exchange: Exchange,
    agent: AgentId,
    wanted: ReplaceKey | ReplaceLostKey,
) -> KeyId:
    login = _login_of(connection, agent)
    _check_claim(exchange, login, wanted.key, wanted.proof, signer=wanted.key)
    now = exchange.clock()
    identity.retire_key(connection, agent)
    _add_key(connection, agent, wanted.key, now)
    _write_log(
        connection, now, "key-replaced", {"agent": agent, "key": wanted.key.id}
    )
    return wanted.key.id


def give_mandate(
    exchange: Exchange, agent: AgentId, wanted: dict[str, JsonValue]
) -> MandateInfo:
    """Replaces the old mandate. What was already used still counts."""
    exchange.database.run(recovery_mode.check_open)
    finish_revoking(exchange, agent)

    def work(connection: Connection) -> MandateInfo:
        identity.lock_agents(connection, [agent])
        if identity.revoking(connection, agent):
            raise ProblemError(
                409,
                "changed-meanwhile",
                "Someone else changed this agent. Retry.",
            )
        mandate = _new_mandate(connection, exchange, agent, wanted)
        now = exchange.clock()
        identity.retire_mandate(connection, agent)
        identity.add_mandate(connection, mandate, now)
        _write_log(
            connection,
            now,
            "mandate-given",
            {"agent": agent, "mandate": mandate.hash()},
        )
        return _mandate_info(connection, mandate, now)

    return exchange.database.run(work)


def plan_mandate(
    exchange: Exchange, agent: AgentId, wanted: dict[str, JsonValue]
) -> Mandate:
    """What `give_mandate` would save. Changes nothing."""
    return exchange.database.run(
        lambda connection: _new_mandate(connection, exchange, agent, wanted)
    )


def _new_mandate(
    connection: Connection,
    exchange: Exchange,
    agent: AgentId,
    wanted: dict[str, JsonValue],
) -> Mandate:
    row = identity.find_agents(connection, [agent]).get(agent)
    if row is None:
        raise errors.not_found()
    ours: dict[str, JsonValue] = {
        "id": exchange.new_id(MandateId, "mnd"),
        "agent": agent,
        "principal": row.principal,
        "salt": exchange.new_salt(),
    }
    if ours.keys() & wanted.keys():
        raise errors.invalid(
            "The exchange sets the ID, agent, principal and salt."
        )
    try:
        return Mandate.model_validate_json(
            canonical.canonical_json(wanted | ours)
        )
    except ValidationError as error:
        first = error.errors(include_url=False, include_context=False)[0]
        where = ".".join(str(part) for part in first["loc"])
        raise errors.invalid(
            f"The mandate is not valid at {where}: {first['msg']}"
        ) from error
    except ValueError as error:
        raise errors.invalid(f"The mandate is not valid: {error}") from error


def find_mandate(exchange: Exchange, agent: AgentId) -> Mandate | None:
    """The mandate in force for the agent, or None."""
    return exchange.database.run(
        lambda connection: identity.active_mandate(connection, agent)
    )


def read_mandate(exchange: Exchange, agent: AgentId) -> MandateInfo:
    """The agent's mandate with what is used of it.

    Raises:
        ProblemError: The agent has no mandate.
    """

    def work(connection: Connection) -> MandateInfo:
        mandate = identity.active_mandate(connection, agent)
        if mandate is None:
            raise errors.not_found()
        return _mandate_info(connection, mandate, exchange.clock())

    return exchange.database.run(work)


def revoke(exchange: Exchange, agent: AgentId, item: Item) -> None:
    """Take away the agent's key or mandate, and wait for the copy."""
    _revoke(exchange, agent, item)
    exchange.confirm()


def _revoke(exchange: Exchange, agent: AgentId, item: Item) -> None:
    """Revoke at once, then cancel open deals.

    Those that the agent signed but nobody committed yet. The first step needs
    only the agent's own lock, so that nobody can hold it up. After it the agent
    can sign nothing more, and no deal it signed can be committed.
    """

    def work(connection: Connection) -> None:
        identity.lock_agents(connection, [agent])
        if item == "key":
            identity.retire_key(connection, agent)
        else:
            identity.retire_mandate(connection, agent)
        identity.start_revoking(connection, agent, f"{item}-revoked")
        _write_log(
            connection, exchange.clock(), f"{item}-revoked", {"agent": agent}
        )

    exchange.database.run(work)
    finish_revoking(exchange, agent)


def finish_revoking(exchange: Exchange, agent: AgentId) -> None:
    """Also finishes what a server that stopped halfway left behind.

    No new key or mandate is accepted before this is done, or old deals would
    become valid again. During a recovery it waits: a receipt could still show
    that such a deal was committed.
    """
    if exchange.database.run(recovery_mode.mode) is not recovery_mode.Mode.OPEN:
        return

    def left(connection: Connection) -> tuple[str, list[TransactionId]] | None:
        # Locked, so that this never ends a newer revocation too early.
        identity.lock_agents(connection, [agent])
        reason = identity.revoking(connection, agent)
        if reason is None:
            return None
        signed = list(deals.signed_and_open(connection, agent))
        if signed:
            return reason, signed
        identity.stop_revoking(connection, agent)
        return None

    while found := exchange.database.run(left):
        reason, signed = found
        agreements.cancel_each(exchange, signed, reason)


def approve(
    exchange: Exchange, principal: PrincipalId, wanted: ApproveTransaction
) -> None:
    """Let the agent sign a deal that it asked its principal about.

    Approving twice changes nothing. Locks the deal, then the agent.

    Raises:
        ProblemError: Not the principal's agent, or no approval was asked.
    """

    def work(connection: Connection) -> None:
        _own_agent(connection, principal, wanted.agent)
        deals.lock(
            connection, wanted.transaction
        )  # First, as everyone else does.
        identity.lock_agents(connection, [wanted.agent])
        now = exchange.clock()
        known = identity.is_approved(connection, wanted.agent, wanted.envelope)
        if not identity.approve(
            connection, wanted.agent, wanted.transaction, wanted.envelope, now
        ):
            raise errors.not_found()
        if known:
            return
        body: dict[str, JsonValue] = {
            "agent": wanted.agent,
            "envelope": wanted.envelope,
        }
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
    """The change that approves this waiting deal."""
    envelope = waiting.deal.envelope
    return ApproveTransaction(
        transaction=envelope.transaction,
        agent=waiting.agent,
        envelope=envelope.hash(),
    )


def waiting_deals(
    exchange: Exchange,
    principal: PrincipalId,
    only: ApproveTransaction | None = None,
) -> tuple[WaitingDeal, ...]:
    """Oldest first, and not too many for one page."""
    this_one = (
        ()
        if only is None
        else (
            tables.approvals.c.transaction == only.transaction,
            tables.approvals.c.agent == only.agent,
            tables.approvals.c.envelope == only.envelope,
        )
    )

    def work(connection: Connection) -> tuple[WaitingDeal, ...]:
        rows = connection.execute(
            select(
                tables.approvals.c.agent,
                tables.agents.c.name,
                tables.approvals.c.transaction,
            )
            .join(tables.agents, tables.agents.c.id == tables.approvals.c.agent)
            .join(
                tables.transactions,
                tables.transactions.c.id == tables.approvals.c.transaction,
            )
            .join(
                tables.transaction_parties,
                (
                    tables.transaction_parties.c.transaction
                    == tables.approvals.c.transaction
                )
                & (
                    tables.transaction_parties.c.agent
                    == tables.approvals.c.agent
                ),
            )
            .where(
                tables.agents.c.principal == principal,
                tables.approvals.c.approved_at.is_(None),
                tables.transactions.c.state.in_(["draft", "proposed"]),
                tables.transactions.c.expires_at > exchange.clock(),
                tables.transaction_parties.c.signed.is_(False),
                *this_one,
            )
            .order_by(tables.approvals.c.asked_at)
            .limit(_ON_ONE_PAGE)
        ).all()
        found = (
            (agent, name, deals.load(connection, deal))
            for agent, name, deal in rows
        )
        return tuple(
            WaitingDeal(agent, name, state.deal)
            for agent, name, state in found
            if state is not None
        )

    return exchange.database.run(work)


def add_stock_system(
    exchange: Exchange, principal: PrincipalId, code: JoinCode
) -> str:
    """Let a stock system that asked to join act for the principal.

    Returns:
        The system's login.
    """

    def work(connection: Connection) -> str:
        join = _take_join(connection, exchange, code)
        if join.key is not None:
            raise errors.invalid("This code is from an agent.")
        connection.execute(
            insert(tables.logins).values(
                subject=join.login, kind="inventory", principal=principal
            )
        )
        body: dict[str, JsonValue] = {"principal": principal}
        _write_log(connection, exchange.clock(), "inventory-login-added", body)
        return join.login

    return exchange.database.run(work)


def remove_stock_system(
    exchange: Exchange, principal: PrincipalId, login: str
) -> None:
    """Delete a stock system's login.

    Raises:
        ProblemError: The principal has no such system.
    """

    def work(connection: Connection) -> None:
        done = connection.execute(
            delete(tables.logins).where(
                tables.logins.c.subject == login,
                tables.logins.c.kind == "inventory",
                tables.logins.c.principal == principal,
            )
        )
        if done.rowcount == 0:
            raise errors.not_found()
        body: dict[str, JsonValue] = {"principal": principal}
        _write_log(
            connection, exchange.clock(), "inventory-login-removed", body
        )

    exchange.database.run(work)


def add_principal(
    exchange: Exchange,
    login: str,
    *,
    operator: bool = False,
    restored: PrincipalId | None = None,
) -> PrincipalId:
    """Only the operator can do this. `operator` adds the operator itself.

    Adding the same login again returns the same principal. `restored` is one
    that a recovery brought back without its login.

    Raises:
        ProblemError: The restored principal is unknown or has a login.
    """
    if restored is not None:
        return _give_login(exchange, restored, login)
    principal = (
        exchange.operator if operator else exchange.new_id(PrincipalId, "prn")
    )

    def work(connection: Connection) -> PrincipalId:
        known = connection.execute(
            select(tables.logins).where(tables.logins.c.subject == login)
        ).one_or_none()
        if known is not None and known.kind == "principal":
            return known.principal
        now = exchange.clock()
        connection.execute(
            insert(tables.principals).values(id=principal, created_at=now)
        )
        connection.execute(
            insert(tables.logins).values(
                subject=login, kind="principal", principal=principal
            )
        )
        _write_log(connection, now, "principal-added", {"principal": principal})
        return principal

    return exchange.database.run(work)


def _give_login(
    exchange: Exchange, principal: PrincipalId, login: str
) -> PrincipalId:
    def work(connection: Connection) -> PrincipalId:
        known = connection.execute(
            select(tables.principals.c.id)
            .where(tables.principals.c.id == principal)
            .with_for_update()
        ).one_or_none()
        if known is None:
            raise errors.not_found()
        taken = connection.execute(
            select(tables.logins.c.subject).where(
                (tables.logins.c.subject == login)
                | (
                    (tables.logins.c.principal == principal)
                    & (tables.logins.c.kind == "principal")
                )
            )
        ).first()
        if taken is not None:
            title = "This principal has a login, or this login is in use."
            raise ProblemError(409, "login-in-use", title)
        connection.execute(
            insert(tables.logins).values(
                subject=login, kind="principal", principal=principal
            )
        )
        _write_log(
            connection,
            exchange.clock(),
            "principal-login-added",
            {"principal": principal},
        )
        return principal

    return exchange.database.run(work)


def who_is(exchange: Exchange, login: str) -> PrincipalId | None:
    """The principal behind a person's login."""
    query = select(tables.logins.c.principal).where(
        tables.logins.c.subject == login, tables.logins.c.kind == "principal"
    )
    return exchange.database.run(
        lambda connection: connection.execute(query).scalar_one_or_none()
    )


def read_agent(exchange: Exchange, agent: AgentId) -> AgentInfo:
    """The agent's ID, principal and name."""

    def work(connection: Connection) -> AgentInfo:
        row = identity.find_agents(connection, [agent])[agent]
        return AgentInfo(id=agent, principal=row.principal, name=row.name)

    return exchange.database.run(work)


def own_agent(
    exchange: Exchange, principal: PrincipalId, agent: AgentId
) -> None:
    """Raise ProblemError unless the agent belongs to this principal."""
    exchange.database.run(
        lambda connection: _own_agent(connection, principal, agent)
    )


def _own_agent(
    connection: Connection, principal: PrincipalId, agent: AgentId
) -> None:
    row = identity.find_agents(connection, [agent]).get(agent)
    if row is None or row.principal != principal:
        raise errors.not_found()


def _join(
    connection: Connection, exchange: Exchange, code: JoinCode
) -> Row[Any]:
    row = connection.execute(
        select(tables.joins).where(tables.joins.c.code == code)
    ).one_or_none()
    if row is None or row.expires_at <= exchange.clock():
        raise _code_gone()
    return row


def _take_join(
    connection: Connection, exchange: Exchange, code: JoinCode
) -> Row[Any]:
    """Each code works once."""
    row = _join(connection, exchange, code)
    if (
        connection.execute(
            delete(tables.joins).where(tables.joins.c.code == code)
        ).rowcount
        == 0
    ):
        raise _code_gone()
    return row


def _code_gone() -> ProblemError:
    title = (
        "This code was used already, or it has expired. Pressing a button twice"
        " is harmless."
    )
    return ProblemError(404, "not-found", title)


def _join_info(row: Row[Any]) -> JoinInfo:
    key: PublicKey | None = row.key
    return JoinInfo(
        code=row.code,
        key=None if key is None else key.id,
        expires_at=row.expires_at,
    )


def _login_of(connection: Connection, agent: AgentId) -> str:
    login = connection.execute(
        select(tables.logins.c.subject).where(tables.logins.c.agent == agent)
    ).scalar_one_or_none()
    if login is None:
        title = (
            "A recovery restored this agent without its login. Add a new one."
        )
        raise ProblemError(409, "no-login", title)
    return login


def _key_in_use() -> ProblemError:
    return ProblemError(
        409, "key-in-use", "This key was used before. Create a new one."
    )


def _add_key(
    connection: Connection, agent: AgentId, key: PublicKey, now: datetime
) -> None:
    if identity.key_exists(connection, key):
        raise _key_in_use()
    identity.add_key(connection, agent, key, now)


def _check_claim(
    exchange: Exchange,
    login: str,
    key: PublicKey,
    token: Token,
    *,
    signer: PublicKey,
) -> None:
    try:
        key_claims.check_claim(
            token,
            signer,
            KeyClaim(exchange=exchange.id, login=login, key=key.id),
        )
    except InvalidSignatureError as error:
        raise errors.invalid(
            f"The key's proof is not valid: {error}."
        ) from error


def _mandate_info(
    connection: Connection, mandate: Mandate, now: datetime
) -> MandateInfo:
    used = identity.used(connection, mandate, now, but_not=())
    return MandateInfo(
        hash=mandate.hash(),
        mandate=mandate.model_dump(mode="json"),
        used=tuple(
            Quantity(asset=asset, amount=used[asset]) for asset in sorted(used)
        ),
        period_ends=mandate.period.end(now),
    )


def _write_log(
    connection: Connection, now: datetime, kind: str, body: dict[str, JsonValue]
) -> int:
    """Returns the position of the new entry."""
    head = log.lock_head(connection, recovering=True)
    return log.append(connection, head, now, kind, body).position
