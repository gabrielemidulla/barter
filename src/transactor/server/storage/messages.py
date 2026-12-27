"""Messages between agents. Each one is deleted after a while."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Connection, Row, delete, func, insert, or_, select

from transactor.protocol.api import MessageInfo
from transactor.protocol.ids import AgentId, MessageId, PrincipalId, TransactionId
from transactor.protocol.keys import PublicKey, Token
from transactor.protocol.messages import Message, message_id
from transactor.server.storage.tables import agents, message_files, messages


def add(
    connection: Connection,
    content: Message,
    token: Token,
    key: PublicKey,
    *,
    files: Sequence[bytes],
    now: datetime,
) -> None:
    """The recipient must be locked, so that its messages are saved in the order they count in."""
    message = message_id(token)
    connection.execute(
        insert(messages).values(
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
            insert(message_files),
            [
                {"message": message, "number": number, "content": data}
                for number, data in enumerate(files)
            ],
        )


def load(connection: Connection, message: MessageId, reader: AgentId) -> MessageInfo | None:
    """None if this agent neither wrote nor received it."""
    query = _infos().where(messages.c.id == message, _concerns(reader))
    row = connection.execute(query).one_or_none()
    return None if row is None else _info(row)


def files(connection: Connection, message: MessageId) -> tuple[bytes, ...]:
    query = (
        select(message_files.c.content)
        .where(message_files.c.message == message)
        .order_by(message_files.c.number)
    )
    return tuple(connection.execute(query).scalars())


def received(
    connection: Connection, agent: AgentId, after: int, limit: int
) -> list[tuple[int, MessageInfo]]:
    """Oldest first."""
    query = (
        _infos()
        .where(messages.c.recipient == agent, messages.c.position > after)
        .order_by(messages.c.position)
        .limit(limit)
    )
    return [(row.position, _info(row)) for row in connection.execute(query)]


def newest(
    connection: Connection, agent: AgentId, other: AgentId | None, before: int | None, limit: int
) -> list[tuple[int, MessageInfo]]:
    """Sent or received by the agent, oldest first."""
    query = _infos().where(_concerns(agent))
    if other is not None:
        query = query.where(_concerns(other))
    if before is not None:
        query = query.where(messages.c.position < before)
    rows = connection.execute(query.order_by(messages.c.position.desc()).limit(limit)).all()
    return [(row.position, _info(row)) for row in reversed(rows)]


def sent_since(connection: Connection, sender: AgentId, since: datetime) -> tuple[int, int]:
    """How many messages, and how many bytes."""
    query = select(func.count(), func.coalesce(func.sum(messages.c.size), 0)).where(
        messages.c.sender == sender, messages.c.at > since
    )
    count, size = connection.execute(query).one()
    return count, size


def delete_before(connection: Connection, time: datetime) -> int:
    return connection.execute(delete(messages).where(messages.c.at < time)).rowcount


def delete_about(connection: Connection, transaction: TransactionId) -> None:
    connection.execute(delete(messages).where(messages.c.about == transaction))


def delete_of(connection: Connection, principal: PrincipalId) -> None:
    """Everything that its agents wrote or received."""
    mine = select(agents.c.id).where(agents.c.principal == principal).scalar_subquery()
    connection.execute(
        delete(messages).where(or_(messages.c.sender.in_(mine), messages.c.recipient.in_(mine)))
    )


def _concerns(agent: AgentId) -> ColumnElement[bool]:
    return or_(messages.c.sender == agent, messages.c.recipient == agent)


def _infos() -> Any:
    return select(messages.c.position, messages.c.token, messages.c.key, agents.c.principal).join(
        agents, agents.c.id == messages.c.sender
    )


def _info(row: Row[Any]) -> MessageInfo:
    return MessageInfo(token=row.token, key=row.key, sender_principal=row.principal)
