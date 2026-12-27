"""Pass on messages between agents.

An agent reaches only agents that its owner lets it deal with, and only if their
owners let them deal with it. Whoever limits an agent to a few partners so keeps
strangers from talking to it.
"""

from datetime import timedelta

from sqlalchemy import Connection

from transactor.core import mandates
from transactor.protocol import messages
from transactor.protocol.api import (
    MessageInfo,
    MessageList,
    SendMessage,
    WholeMessage,
)
from transactor.protocol.ids import AgentId, MessageId
from transactor.protocol.keys import InvalidSignatureError
from transactor.protocol.messages import Base64, Message
from transactor.server import errors
from transactor.server.errors import ProblemError
from transactor.server.exchange import Exchange
from transactor.server.operations import agreements
from transactor.server.storage import deals, identity, recovery_mode
from transactor.server.storage import messages as storage_messages

# Far less than the time that messages are kept, so nobody can send an old one
# again.
_CLOCKS_DIFFER = timedelta(hours=1)
_DAY = timedelta(days=1)


def send(
    exchange: Exchange, agent: AgentId, wanted: SendMessage
) -> MessageInfo:
    """Sending the same signed message again changes nothing."""
    new = messages.message_id(wanted.token)
    files = tuple(file.data for file in wanted.files)

    def work(connection: Connection) -> MessageInfo:
        recovery_mode.check_open(connection)
        key = identity.active_key(connection, agent)
        try:
            if key is None:
                raise InvalidSignatureError("there is no active key")
            message = messages.open_message(wanted.token, key)
        except InvalidSignatureError as error:
            title = (
                "The message is not signed with your active key, or it is not a"
                " valid one."
            )
            raise ProblemError(409, "wrong-signature", title) from error
        if (message.exchange, message.sender) != (exchange.id, agent):
            raise errors.invalid(
                "This message is for another exchange, or from another agent."
            )
        if len(files) != len(message.files) or not all(
            info.fits(data)
            for info, data in zip(message.files, files, strict=True)
        ):
            raise errors.invalid(
                "The files are not the ones that the message names."
            )

        if message.about is not None:
            # Or a message about a deal could be saved while the deal is erased.
            deals.lock(connection, message.about, shared=True)
        identity.lock_agents(connection, {agent, message.recipient})
        known = storage_messages.load(connection, new, agent)
        if known is not None:
            return known
        if identity.active_key(connection, agent) != key:
            raise ProblemError(
                409, "wrong-signature", "Your key was just replaced or revoked."
            )
        now = exchange.clock()
        if abs(now - message.sent_at) > _CLOCKS_DIFFER:
            raise errors.invalid(
                "The message has a wrong time. Check the clock of your machine."
            )
        _check_contact(connection, exchange, message)
        _check_deal(connection, message)
        count, size = storage_messages.sent_since(connection, agent, now - _DAY)
        size += len(wanted.token) + sum(map(len, files))
        if (
            count >= exchange.messages_per_day
            or size > exchange.message_bytes_per_day
        ):
            title = (
                "You have sent too much in the last 24 hours. Try again"
                " tomorrow."
            )
            raise ProblemError(429, "too-many-messages", title)
        storage_messages.add(
            connection, message, wanted.token, key, files=files, now=now
        )
        saved = storage_messages.load(connection, new, agent)
        assert saved is not None  # noqa: S101
        return saved

    return exchange.database.run(work)


def _check_contact(
    connection: Connection, exchange: Exchange, message: Message
) -> None:
    sender, recipient = message.sender, message.recipient
    if sender == recipient:
        raise errors.invalid("You cannot write to yourself.")
    agents = identity.find_agents(connection, {sender, recipient})
    now = exchange.clock()
    mine = identity.active_mandate(connection, sender)
    if mine is None or now >= mine.expires_at:
        title = (
            "You have no valid mandate, so you cannot write to anyone. Tell"
            " your owner."
        )
        raise ProblemError(409, "mandate-does-not-allow-it", title)
    if recipient in agents and not mandates.allows_contact(
        mine, agents[recipient].principal, now
    ):
        title = (
            "Your mandate does not let you deal with this agent's owner. Tell"
            " your owner."
        )
        raise ProblemError(409, "mandate-does-not-allow-it", title)
    theirs = identity.active_mandate(connection, recipient)
    if theirs is None or not mandates.allows_contact(
        theirs, agents[sender].principal, now
    ):
        # The same answer for each reason, because the reason is not the
        # sender's business.
        title = "This agent does not exist, or it takes no messages from you."
        raise ProblemError(409, "not-reachable", title)


def _check_deal(connection: Connection, message: Message) -> None:
    if message.about is None:
        return
    for reader in (message.sender, message.recipient):
        if not agreements.can_read(connection, reader, message.about):
            raise errors.invalid(
                "Both of you must be able to see the deal that a message is"
                " about."
            )


def find(
    exchange: Exchange,
    agent: AgentId,
    *,
    other: AgentId | None,
    before: int | None,
    limit: int,
) -> MessageList:
    """The newest messages the agent sent or received, oldest first.

    Args:
        exchange: The exchange.
        agent: Who asks.
        other: Only messages with this agent.
        before: Only messages before this position, to page back.
        limit: The largest number to return.
    """

    def work(connection: Connection) -> MessageList:
        found = storage_messages.newest(connection, agent, other, before, limit)
        return MessageList(
            items=tuple(info for _, info in found),
            earlier=found[0][0] if len(found) == limit else None,
        )

    return exchange.database.run(work)


def read(
    exchange: Exchange, agent: AgentId, message: MessageId
) -> WholeMessage:
    """One message with its files.

    Raises:
        ProblemError: The agent neither sent nor received such a message.
    """

    def work(connection: Connection) -> WholeMessage:
        info = storage_messages.load(connection, message, agent)
        if info is None:
            raise errors.not_found()
        files = tuple(
            Base64.of(data)
            for data in storage_messages.files(connection, message)
        )
        return WholeMessage(info=info, files=files)

    return exchange.database.run(work)
