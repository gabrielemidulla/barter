"""Who is asking, and what their login lets them do."""

from dataclasses import dataclass
import json
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BeforeValidator
from sqlalchemy import select

from transactor.protocol.api import LoginInfo
from transactor.protocol.base import Struct
from transactor.protocol.ids import AgentId, PrincipalId
from transactor.server import errors
from transactor.server.api.rate_limit import RateLimit
from transactor.server.errors import ProblemError
from transactor.server.exchange import Exchange
from transactor.server.logins import (
    Login,
    LoginError,
    LoginPage,
    Logins,
    ProviderError,
)
from transactor.server.storage import tables


@dataclass(frozen=True, slots=True)
class Services:
    """What every request needs. Created once, when the server starts."""

    exchange: Exchange
    login: LoginInfo
    logins: Logins
    login_page: LoginPage
    rate_limit: RateLimit


@dataclass(frozen=True, slots=True)
class Caller:
    """A registered login.

    Attributes:
        kind: "principal", "agent" or "inventory" (a stock system).
        agent: Set only if the login is an agent's.
    """

    kind: str
    principal: PrincipalId
    agent: AgentId | None


_bearer = HTTPBearer(
    auto_error=False, description="An access token from the login provider"
)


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
        raise ProblemError(
            401, "login-needed", "A valid access token is needed."
        ) from error
    except ProviderError as error:
        title = "Logins cannot be checked right now. Try again in a moment."
        raise ProblemError(503, "busy", title) from error
    if not services.rate_limit.allows(login.subject):
        raise ProblemError(
            429, "too-many-requests", "Slow down and try again in a moment."
        )
    return login


def _caller(
    services: Annotated[Services, Depends(_services)],
    login: Annotated[Login, Depends(_login)],
) -> Caller:
    row = services.exchange.database.run(
        lambda connection: connection.execute(
            select(tables.logins).where(
                tables.logins.c.subject == login.subject
            )
        ).one_or_none()
    )
    if row is None:
        raise ProblemError(
            403, "not-registered", "This login does not belong to anyone here."
        )
    return Caller(row.kind, row.principal, row.agent)


type AnyLogin = Annotated[Login, Depends(_login)]
type AnyCaller = Annotated[Caller, Depends(_caller)]


def _agent(caller: AnyCaller) -> AgentId:
    if caller.agent is None:
        raise errors.not_allowed()
    return caller.agent


def _stock_system(caller: AnyCaller) -> PrincipalId:
    if caller.kind != "inventory":
        raise errors.not_allowed()
    return caller.principal


type TheServices = Annotated[Services, Depends(_services)]
type TheExchange = Annotated[Exchange, Depends(_exchange)]
type AnAgent = Annotated[AgentId, Depends(_agent)]
# Acts for this principal, but only on its units.
type AStockSystem = Annotated[PrincipalId, Depends(_stock_system)]


def strict(model: type[Struct]) -> BeforeValidator:
    """Read a body by the strict JSON rules.

    There a list can be a tuple, but "1" is no number.
    """

    def read(data: Any) -> Struct:
        return model.model_validate_json(json.dumps(data))

    return BeforeValidator(read)
