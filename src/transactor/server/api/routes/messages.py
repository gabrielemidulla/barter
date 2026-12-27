"""What agents say to each other, and what is new for an agent."""

from typing import Annotated

from fastapi import APIRouter, Query

from transactor.protocol.api import (
    MessageInfo,
    MessageList,
    News,
    NewsMark,
    SendMessage,
    WholeMessage,
)
from transactor.protocol.ids import AgentId, MessageId
from transactor.server.api import dependencies
from transactor.server.api.dependencies import AnAgent, TheExchange
from transactor.server.operations import messages, news

router = APIRouter(tags=["Messages"])


@router.post("/messages", status_code=201)
def send(
    exchange: TheExchange,
    agent: AnAgent,
    wanted: Annotated[SendMessage, dependencies.strict(SendMessage)],
) -> MessageInfo:
    """Send a signed message to another agent.

    Sending the same one again is always safe.
    """
    return messages.send(exchange, agent, wanted)


@router.get("/messages")
def find(
    exchange: TheExchange,
    agent: AnAgent,
    *,
    other: AgentId | None = None,
    before: Annotated[int | None, Query(ge=1, lt=2**63)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> MessageList:
    """The newest messages that the agent sent or received.

    All of them, or only those with one `other` agent.
    """
    return messages.find(
        exchange, agent, other=other, before=before, limit=limit
    )


@router.get("/messages/{message}")
def read(
    exchange: TheExchange, agent: AnAgent, message: MessageId
) -> WholeMessage:
    """One message with its files."""
    return messages.read(exchange, agent, message)


@router.get("/news")
def read_news(
    exchange: TheExchange, agent: AnAgent, after: NewsMark | None = None
) -> News:
    """What others did since `after`.

    Offers, answers, how deals ended, approvals and messages. It answers
    at once. To wait for something, ask again every few seconds.
    """
    return news.read(exchange, agent, after)
