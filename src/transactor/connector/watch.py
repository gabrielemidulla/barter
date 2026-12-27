"""Wakes an agent when others did something.

The command that it runs gets no words of other agents, only the agent's own
tools can show them.
"""

from collections.abc import Callable, Sequence
import logging
from threading import Event

from transactor.connector.agent import Agent
from transactor.connector.errors import ConnectorError, DishonestError
from transactor.protocol.api import News

_LOOK_EVERY = 5.0
_AFTER_FAILURE = 60.0
_log = logging.getLogger(__name__)


def watch(
    agent: Agent,
    wake: Callable[[str], bool],
    stop: Event,
    *,
    every: float = _LOOK_EVERY,
    after_failure: float = _AFTER_FAILURE,
) -> None:
    """Calls `wake` with a short summary.

    If it returns False, it is called again later.

    News that the agent has read itself in the meantime wake nobody.
    """
    kept = mark = agent.mailbox.last_read()
    while not stop.is_set():
        if (now := agent.mailbox.last_read()) != kept:
            kept = mark = now
        try:
            news = agent.mailbox.look(mark)
        except DishonestError:
            raise
        except ConnectorError as error:
            _log.warning("Looking again later: %s", error)
            stop.wait(after_failure)
            continue
        if not (news.deals or news.messages):
            mark = news.mark
            stop.wait(every)
        elif wake(summary(news)):
            mark = news.mark
        else:
            stop.wait(after_failure)


def summary(news: News) -> str:
    """Says how many deals and messages are new, and no more."""
    parts = [_count(news.deals, "deal"), _count(news.messages, "message")]
    more = " or more" if news.more else ""
    return f"New: {' and '.join(part for part in parts if part)}{more}."


def _count(items: Sequence[object], what: str) -> str:
    return (
        ""
        if not items
        else f"{len(items)} {what}{'' if len(items) == 1 else 's'}"
    )
