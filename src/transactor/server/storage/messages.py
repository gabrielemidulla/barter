"""Messages between agents. Each one is deleted after a while."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Connection,
    Row,
    delete,
    func,
    insert,
    or_,
    select,
)

from transactor.protocol import messages
from transactor.protocol.api import MessageInfo
from transactor.protocol.ids import (
    AgentId,
    MessageId,
    PrincipalId,
    TransactionId,
)
from transactor.protocol.keys import PublicKey, Token
from transactor.protocol.messages import Message
from transactor.server.storage import tables


def add(
    connection: Connection,
    content: Message,
    token: Token,
    key: PublicKey,
    *,
    files: Sequence[bytes],
    now: datetime,
) -> None:
    """Save a message and its files.

    The recipient must be locked, so that its messages are saved in the order
    they count in.
    """
    message = messages.message_id(token)
    connection.execute(
        insert(tables.messages).values(
            id=message,
            sender=content.sender,
            recipient=content.recipient,
            about=content.about,
            at=now,
            size=len(token) + sum(map(len, files)),
            token=token,
            key=key,
        )
    )
    if files:
        connection.execute(
            insert(tables.message_files),
            [
                {"message": message, "number": number, "content": data}
                for number, data in enumerate(files)
            ],
        )


def load(
    connection: Connection, message: MessageId, reader: AgentId
) -> MessageInfo | None:
    """None if this agent neither wrote nor received it."""
    query = _infos().where(tables.messages.c.id == message, _concerns(reader))
    row = connection.execute(query).one_or_none()
    return None if row is None else _info(row)


def files(connection: Connection, message: MessageId) -> tuple[bytes, ...]:
    """The files of a message, in order."""
    query = (
        select(tables.message_files.c.content)
        .where(tables.message_files.c.message == message)
        .order_by(tables.message_files.c.number)
    )
    return tuple(connection.execute(query).scalars())


def received(
    connection: Connection, agent: AgentId, after: int, limit: int
) -> list[tuple[int, MessageInfo]]:
    """Oldest first."""
    query = (
        _infos()
        .where(
            tables.messages.c.recipient == agent,
            tables.messages.c.position > after,
        )
        .order_by(tables.messages.c.position)
        .limit(limit)
    )
    return [(row.position, _info(row)) for row in connection.execute(query)]


def newest(
    connection: Connection,
    agent: AgentId,
    other: AgentId | None,
    before: int | None,
    limit: int,
) -> list[tuple[int, MessageInfo]]:
    """Sent or received by the agent, oldest first."""
    query = _infos().where(_concerns(agent))
    if other is not None:
        query = query.where(_concerns(other))
    if before is not None:
        query = query.where(tables.messages.c.position < before)
    rows = connection.execute(
        query.order_by(tables.messages.c.position.desc()).limit(limit)
    ).all()
    return [(row.position, _info(row)) for row in reversed(rows)]


def sent_since(
    connection: Connection, sender: AgentId, since: datetime
) -> tuple[int, int]:
    """How many messages, and how many bytes."""
    query = select(
        func.count(), func.coalesce(func.sum(tables.messages.c.size), 0)
    ).where(tables.messages.c.sender == sender, tables.messages.c.at > since)
    count, size = connection.execute(query).one()
    return count, size


def delete_before(connection: Connection, time: datetime) -> int:
    """Delete messages older than `time`. Returns how many."""
    return connection.execute(
        delete(tables.messages).where(tables.messages.c.at < time)
    ).rowcount


def delete_about(connection: Connection, transaction: TransactionId) -> None:
    """Delete the messages about one deal."""
    connection.execute(
        delete(tables.messages).where(tables.messages.c.about == transaction)
    )


def delete_of(connection: Connection, principal: PrincipalId) -> None:
    """Everything that its agents wrote or received."""
    mine = (
        select(tables.agents.c.id)
        .where(tables.agents.c.principal == principal)
        .scalar_subquery()
    )
    connection.execute(
        delete(tables.messages).where(
            or_(
                tables.messages.c.sender.in_(mine),
                tables.messages.c.recipient.in_(mine),
            )
        )
    )


def _concerns(agent: AgentId) -> ColumnElement[bool]:
    return or_(
        tables.messages.c.sender == agent, tables.messages.c.recipient == agent
    )


def _infos() -> Any:
    return select(
        tables.messages.c.position,
        tables.messages.c.token,
        tables.messages.c.key,
        tables.agents.c.principal,
    ).join(tables.agents, tables.agents.c.id == tables.messages.c.sender)


def _info(row: Row[Any]) -> MessageInfo:
    return MessageInfo(
        token=row.token, key=row.key, sender_principal=row.principal
    )
