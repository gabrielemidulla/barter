"""Tell an agent what others did since it last asked."""

from datetime import timedelta

from sqlalchemy import Connection

from transactor.protocol.api import News, NewsMark
from transactor.protocol.ids import AgentId
from transactor.server.exchange import Exchange
from transactor.server.operations import agreements
from transactor.server.storage import deals, messages, news
from transactor.server.storage.news import Mark

_AT_ONCE = 50
_RECENTLY = timedelta(days=7)


def read(exchange: Exchange, agent: AgentId, after: NewsMark | None) -> News:
    """What others did since the mark.

    Without a mark, or with one from before a restore: whatever may still
    matter.
    """

    def work(connection: Connection) -> News:
        now = news.now(connection)
        known = None if after is None else _read(after)
        if known is not None and known.database != now.database:
            known = None
        start = known or Mark(now.database, -1, 0)
        changed = deals.changed(
            connection,
            agent,
            start.entry,
            now.entry,
            limit=_AT_ONCE,
            ended_after=exchange.clock() - _RECENTLY if known is None else None,
        )
        received = messages.received(connection, agent, start.message, _AT_ONCE)
        mark = Mark(
            now.database,
            changed[-1][0] if len(changed) == _AT_ONCE else now.entry,
            received[-1][0] if received else start.message,
        )
        return News(
            deals=tuple(
                agreements.describe(connection, agent, state)
                for _, state in changed
            ),
            messages=tuple(info for _, info in received),
            more=_AT_ONCE in (len(changed), len(received)),
            mark=NewsMark(".".join(map(str, mark))),
        )

    return exchange.database.run(work)


def _read(mark: NewsMark) -> Mark:
    database, entry, message = mark.split(".")
    return Mark(database, int(entry), int(message))
