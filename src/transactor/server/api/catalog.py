"""What anyone with a login can look up, and what only the operator can change."""

from typing import Annotated

from fastapi import APIRouter

from transactor.protocol.api import (
    AddPrincipal,
    AgentInfo,
    Cancelled,
    DisableTemplate,
    ExchangeInfo,
    PrincipalInfo,
    TemplateInfo,
)
from transactor.server.api.callers import AnOperator, AnyCaller, TheExchange, strict
from transactor.server.operations import catalog, people
from transactor.server.problems import not_found

router = APIRouter()


@router.get("/exchange", tags=["Catalog"])
def exchange_info(exchange: TheExchange) -> ExchangeInfo:
    return ExchangeInfo(id=exchange.id, operator=exchange.operator, key=exchange.key.public)


@router.get("/templates", tags=["Catalog"])
def templates(exchange: TheExchange, caller: AnyCaller) -> tuple[TemplateInfo, ...]:
    del caller
    return catalog.available(exchange)


@router.get("/agents", tags=["Catalog"])
def agents(exchange: TheExchange, caller: AnyCaller) -> tuple[AgentInfo, ...]:
    """Agents that chose to be listed."""
    del caller
    return catalog.listed_agents(exchange)


@router.post("/templates/disable", tags=["Operator"])
def disable(
    exchange: TheExchange,
    operator: AnOperator,
    wanted: Annotated[DisableTemplate, strict(DisableTemplate)],
) -> Cancelled:
    """Refuse new deals of this kind and cancel the open ones."""
    del operator
    try:
        return Cancelled(cancelled=catalog.disable(exchange, wanted.name, wanted.version))
    except catalog.CatalogError as error:
        raise not_found() from error


@router.post("/principals", status_code=201, tags=["Operator"])
def add_principal(
    exchange: TheExchange,
    operator: AnOperator,
    wanted: Annotated[AddPrincipal, strict(AddPrincipal)],
) -> PrincipalInfo:
    del operator
    return PrincipalInfo(id=people.add_principal(exchange, wanted.login))
