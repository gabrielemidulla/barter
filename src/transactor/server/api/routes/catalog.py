"""What anyone can look up."""

from fastapi import APIRouter

from transactor.protocol.api import AgentInfo, ExchangeInfo, TemplateInfo
from transactor.server.api.dependencies import (
    AnyCaller,
    TheExchange,
    TheServices,
)
from transactor.server.operations import catalog, recovery

router = APIRouter()


@router.get("/exchange", tags=["Catalog"])
def exchange_info(services: TheServices) -> ExchangeInfo:
    """Needs no login, because agents learn here where to log in."""
    exchange = services.exchange
    return ExchangeInfo(
        id=exchange.id,
        operator=exchange.operator,
        key=exchange.key.public,
        login=services.login,
        **recovery.state(exchange),
    )


@router.get("/templates", tags=["Catalog"])
def templates(
    exchange: TheExchange, caller: AnyCaller
) -> tuple[TemplateInfo, ...]:
    """The kinds of deal that are offered."""
    del caller
    return catalog.available(exchange)


@router.get("/agents", tags=["Catalog"])
def agents(exchange: TheExchange, caller: AnyCaller) -> tuple[AgentInfo, ...]:
    """Agents that chose to be listed."""
    del caller
    return catalog.listed_agents(exchange)
