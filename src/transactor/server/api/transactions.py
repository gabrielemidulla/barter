"""Deals, as an agent sees them."""

from typing import Annotated

from fastapi import APIRouter, Query, Response

from transactor.protocol.api import (
    CreateTransaction,
    HandIn,
    ReceiptInfo,
    SignTransaction,
    StateName,
    TransactionInfo,
    TransactionList,
)
from transactor.protocol.ids import AgentId, TransactionId
from transactor.server.api.callers import AnAgent, TheExchange, strict
from transactor.server.operations import agreements, recovery
from transactor.server.storage.deals import Scope

router = APIRouter(prefix="/transactions", tags=["Transactions"])


@router.post("", status_code=201)
def create(
    exchange: TheExchange,
    agent: AnAgent,
    wanted: Annotated[CreateTransaction, strict(CreateTransaction)],
) -> TransactionInfo:
    """Draft a deal and see exactly what it would do. The same request ID returns the same draft."""
    return agreements.create(exchange, agent, wanted)


@router.get("")
def find(
    exchange: TheExchange,
    agent: AnAgent,
    *,
    scope: Scope = "mine",
    initiator: AgentId | None = None,
    state: Annotated[list[StateName], Query()] = [],  # noqa: B006
    after: Annotated[int, Query(ge=0, lt=2**63)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TransactionList:
    """The agent's own deals, or open public listings. Oldest first.

    To hear about new offers, use `/news`. Here, deals drafted at the same moment can appear in
    either order.
    """
    return agreements.find(
        exchange,
        agent,
        scope=scope,
        initiator=initiator,
        states=state,
        after=after,
        limit=limit,
    )


@router.post("/handed-in", status_code=204)
def hand_in(exchange: TheExchange, agent: AnAgent, item: Annotated[HandIn, strict(HandIn)]) -> None:
    """After a restore: what the agent still knows about a deal that the backup may have lost."""
    recovery.hand_in(exchange, agent, item)


@router.get("/{transaction}")
def read(exchange: TheExchange, agent: AnAgent, transaction: TransactionId) -> TransactionInfo:
    return agreements.read(exchange, agent, transaction)


@router.post("/{transaction}/statements", responses={202: {"model": TransactionInfo}})
def sign(
    exchange: TheExchange,
    agent: AnAgent,
    transaction: TransactionId,
    request: Annotated[SignTransaction, strict(SignTransaction)],
    response: Response,
) -> TransactionInfo:
    """Propose, accept, reject, withdraw or commit, as the signed statement says.

    The answer is 202 if the agent's principal has to approve first. Sending the same
    statement again is always safe.
    """
    info = agreements.sign(exchange, agent, transaction, request)
    if info.waiting_for_approval:
        response.status_code = 202
    return info


@router.post("/{transaction}/discard")
def discard(exchange: TheExchange, agent: AnAgent, transaction: TransactionId) -> TransactionInfo:
    """Throw away a draft."""
    return agreements.discard(exchange, agent, transaction)


@router.get("/{transaction}/receipt")
def receipt(exchange: TheExchange, agent: AnAgent, transaction: TransactionId) -> ReceiptInfo:
    """Everything needed to check the deal offline."""
    return agreements.receipt(exchange, agent, transaction)
