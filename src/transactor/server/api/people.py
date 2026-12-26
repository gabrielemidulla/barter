"""Joining, and what an agent manages itself. Its owner's changes are in `confirm.py`."""

from typing import Annotated

from fastapi import APIRouter

from transactor.protocol.api import (
    AgentInfo,
    JoinInfo,
    KeyInfo,
    MandateInfo,
    ReplaceKey,
    RequestJoin,
)
from transactor.server.api.callers import AnAgent, AnyLogin, TheExchange, strict
from transactor.server.operations import people

router = APIRouter(tags=["Agents"])


@router.post("/joins", status_code=201)
def request_join(
    exchange: TheExchange, login: AnyLogin, wanted: Annotated[RequestJoin, strict(RequestJoin)]
) -> JoinInfo:
    """For a new agent or stock system. An owner confirms its code."""
    return people.request_join(exchange, login.subject, wanted)


@router.get("/me")
def me(exchange: TheExchange, agent: AnAgent) -> AgentInfo:
    return people.read_agent(exchange, agent)


@router.get("/me/mandate")
def my_mandate(exchange: TheExchange, agent: AnAgent) -> MandateInfo:
    return people.read_mandate(exchange, agent)


@router.put("/me/key")
def replace_my_key(
    exchange: TheExchange,
    agent: AnAgent,
    wanted: Annotated[ReplaceKey, strict(ReplaceKey)],
) -> KeyInfo:
    """A routine change. The old key signs the new one."""
    return KeyInfo(id=people.replace_key(exchange, agent, wanted))
