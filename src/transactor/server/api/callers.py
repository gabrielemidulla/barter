"""Who is asking, and what their login lets them do."""

import json
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BeforeValidator
from sqlalchemy import select

from transactor.protocol.ids import AgentId, PrincipalId
from transactor.protocol.struct import Struct
from transactor.server.api.limits import RateLimit
from transactor.server.exchange import Exchange
from transactor.server.logins import Login, LoginError, Logins, ProviderError
from transactor.server.problems import ProblemError, not_allowed
from transactor.server.storage.tables import logins


@dataclass(frozen=True, slots=True)
class Services:
    """What every request needs. Created once, when the server starts."""

    exchange: Exchange
    logins: Logins
    rate_limit: RateLimit


@dataclass(frozen=True, slots=True)
class Caller:
    kind: str
    principal: PrincipalId
    agent: AgentId | None
    fresh: bool


_bearer = HTTPBearer(auto_error=False, description="An access token from the login provider")


def _services(request: Request) -> Services:
    return request.app.state.services


def _exchange(services: Annotated[Services, Depends(_services)]) -> Exchange:
    return services.exchange


def _login(
    services: Annotated[Services, Depends(_services)],
    sent: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Login:
    try:
        if sent is None:
            raise LoginError("no access token")
        login = services.logins.check(sent.credentials)
    except LoginError as error:
        raise ProblemError(401, "login-needed", "A valid access token is needed.") from error
    except ProviderError as error:
        title = "Logins cannot be checked right now. Try again in a moment."
        raise ProblemError(503, "busy", title) from error
    if not services.rate_limit.allows(login.subject):
        raise ProblemError(429, "too-many-requests", "Slow down and try again in a moment.")
    return login


def _caller(
    services: Annotated[Services, Depends(_services)], login: Annotated[Login, Depends(_login)]
) -> Caller:
    row = services.exchange.database.run(
        lambda connection: connection.execute(
            select(logins).where(logins.c.subject == login.subject)
        ).one_or_none()
    )
    if row is None:
        raise ProblemError(403, "not-registered", "This login does not belong to anyone here.")
    return Caller(row.kind, row.principal, row.agent, login.fresh)


type AnyLogin = Annotated[Login, Depends(_login)]
type AnyCaller = Annotated[Caller, Depends(_caller)]


def _agent(caller: AnyCaller) -> AgentId:
    if caller.agent is None:
        raise not_allowed()
    return caller.agent


def _principal(caller: AnyCaller) -> PrincipalId:
    if caller.kind != "principal":
        raise not_allowed()
    return caller.principal


def _confirmed_principal(caller: AnyCaller) -> PrincipalId:
    """An old login is not enough here, because an agent could have found it."""
    principal = _principal(caller)
    if not caller.fresh:
        raise ProblemError(403, "log-in-again", "Log in again to confirm this change.")
    return principal


def _operator(
    principal: Annotated[PrincipalId, Depends(_confirmed_principal)],
    exchange: Annotated[Exchange, Depends(_exchange)],
) -> PrincipalId:
    if principal != exchange.operator:
        raise not_allowed()
    return principal


def _asset_manager(caller: AnyCaller) -> PrincipalId:
    return caller.principal if caller.kind == "inventory" else _confirmed_principal(caller)


type TheExchange = Annotated[Exchange, Depends(_exchange)]
type AnAgent = Annotated[AgentId, Depends(_agent)]
type APrincipal = Annotated[PrincipalId, Depends(_principal)]
type AConfirmedPrincipal = Annotated[PrincipalId, Depends(_confirmed_principal)]
type AnOperator = Annotated[PrincipalId, Depends(_operator)]
type AnAssetManager = Annotated[PrincipalId, Depends(_asset_manager)]


def strict(model: type[Struct]) -> BeforeValidator:
    """Read a body by the strict JSON rules, where a list can be a tuple but "1" is no number."""

    def read(data: Any) -> Struct:
        return model.model_validate_json(json.dumps(data))

    return BeforeValidator(read)
