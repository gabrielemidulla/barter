"""What a principal manages: its agents, their keys and mandates, and approvals."""

from typing import Annotated, Literal

from fastapi import APIRouter

from transactor.protocol.api import (
    AddInventoryLogin,
    AgentInfo,
    ApproveTransaction,
    GiveMandate,
    InventoryLogin,
    JoinCode,
    JoinInfo,
    KeyInfo,
    Label,
    MandateInfo,
    RegisterAgent,
    ReplaceKey,
    RequestJoin,
    WaitingApproval,
)
from transactor.protocol.ids import AgentId
from transactor.server.api.callers import (
    AConfirmedPrincipal,
    AnAgent,
    AnyLogin,
    APrincipal,
    TheExchange,
    strict,
)
from transactor.server.operations import people

router = APIRouter(tags=["Principals"])


@router.post("/joins", status_code=201, tags=["Joining"])
def request_join(
    exchange: TheExchange, login: AnyLogin, wanted: Annotated[RequestJoin, strict(RequestJoin)]
) -> JoinInfo:
    """For a new agent or stock system. A principal enters the code to approve it."""
    return people.request_join(exchange, login.subject, wanted)


@router.get("/joins/{code}", tags=["Joining"])
def read_join(exchange: TheExchange, principal: APrincipal, code: JoinCode) -> JoinInfo:
    del principal
    return people.read_join(exchange, code)


@router.post("/agents", status_code=201)
def register_agent(
    exchange: TheExchange,
    principal: AConfirmedPrincipal,
    wanted: Annotated[RegisterAgent, strict(RegisterAgent)],
) -> AgentInfo:
    return people.register_agent(exchange, principal, wanted)


@router.put("/agents/{agent}/key")
def replace_lost_key(
    exchange: TheExchange,
    principal: AConfirmedPrincipal,
    agent: AgentId,
    wanted: Annotated[ReplaceKey, strict(ReplaceKey)],
) -> KeyInfo:
    """Cancels every open deal that the old key signed."""
    people.own_agent(exchange, principal, agent)
    return KeyInfo(id=people.replace_lost_key(exchange, agent, wanted))


@router.put("/agents/{agent}/mandate")
def give_mandate(
    exchange: TheExchange,
    principal: AConfirmedPrincipal,
    agent: AgentId,
    wanted: Annotated[GiveMandate, strict(GiveMandate)],
) -> MandateInfo:
    people.own_agent(exchange, principal, agent)
    return people.give_mandate(exchange, agent, wanted)


@router.delete("/agents/{agent}/{item}", status_code=204)
def revoke(
    exchange: TheExchange,
    principal: AConfirmedPrincipal,
    agent: AgentId,
    item: Literal["key", "mandate"],
) -> None:
    """Takes effect at once and cancels the agent's open deals."""
    people.own_agent(exchange, principal, agent)
    people.revoke(exchange, agent, item)


@router.get("/approvals")
def waiting_approvals(exchange: TheExchange, principal: APrincipal) -> tuple[WaitingApproval, ...]:
    return people.waiting_approvals(exchange, principal)


@router.post("/approvals", status_code=204)
def approve(
    exchange: TheExchange,
    principal: AConfirmedPrincipal,
    wanted: Annotated[ApproveTransaction, strict(ApproveTransaction)],
) -> None:
    people.approve(exchange, principal, wanted)


@router.post("/inventory-logins", status_code=201)
def add_inventory_login(
    exchange: TheExchange,
    principal: AConfirmedPrincipal,
    wanted: Annotated[AddInventoryLogin, strict(AddInventoryLogin)],
) -> InventoryLogin:
    login = people.add_inventory_login(exchange, principal, wanted.code)
    return InventoryLogin(login=Label(login))


@router.post("/inventory-logins/remove", status_code=204)
def remove_inventory_login(
    exchange: TheExchange,
    principal: AConfirmedPrincipal,
    wanted: Annotated[InventoryLogin, strict(InventoryLogin)],
) -> None:
    people.remove_inventory_login(exchange, principal, wanted.login)


@router.get("/me/mandate", tags=["Agents"])
def my_mandate(exchange: TheExchange, agent: AnAgent) -> MandateInfo:
    return people.read_mandate(exchange, agent)


@router.put("/me/key", tags=["Agents"])
def replace_my_key(
    exchange: TheExchange,
    agent: AnAgent,
    wanted: Annotated[ReplaceKey, strict(ReplaceKey)],
) -> KeyInfo:
    """A routine change. The old key signs the new one."""
    return KeyInfo(id=people.replace_key(exchange, agent, wanted))
