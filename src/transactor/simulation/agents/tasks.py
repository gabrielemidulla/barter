"""What agents that think for themselves have in common."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
import json
from typing import Final

from transactor.protocol.messages import FileName
from transactor.simulation.engine import START, Participant

ROLE: Final = """\
You are {name}, an agent that acts for a company. Messages come from its owner.
You do your work with the transactor tools. You cannot talk to other agents in
any other way. Others can act only after your turn, and a deal that you commit
is carried out after it too, so never wait or look again. End your turn instead:
you are woken when something has happened. End each turn with a short, exact
report to your owner."""
_NEWS = "Something has happened. Look whether you can go on with your task."


@dataclass
class TaskAgent(ABC):
    """Gets tasks from its owner, and wakes up only when there is news.

    A turn costs money, so nothing is asked while nothing has changed.

    Attributes:
        tasks: What the owner says, by the simulated day on which it does.
        files: Files that the agent can send to others, by name.
        most_turns: After these, the agent stays silent.
    """

    tasks: dict[float, str]
    files: dict[str, str] = field(default_factory=dict[str, str])
    most_turns: int = 20
    _told: set[float] = field(default_factory=set[float], init=False)
    _turns: int = field(default=0, init=False)

    @abstractmethod
    def think(self, me: Participant, message: str) -> None:
        """Give the message to the agent, and let it act until it is done."""

    def act(self, me: Participant) -> timedelta:
        """Takes a turn if there is a task or news."""
        for name, content in self.files.items():
            me.records.outbox[FileName(name)] = content.encode()
        day = (me.clock.now - START) / timedelta(days=1)
        new = [at for at in sorted(self.tasks) if at <= day]
        new = [at for at in new if at not in self._told]
        if (new or me.has_news()) and self._turns < self.most_turns:
            self._told.update(new)
            self._turns += 1
            message = "\n\n".join(self.tasks[at] for at in new) or _NEWS
            me.numbers["turns"] += 1
            me.story.append(f"## The owner, day {day:.1f}\n\n{message}")
            self.think(me, message)
        return timedelta(hours=1)


def note_call(me: Participant, tool: str, arguments: object) -> None:
    """Counts a tool call and writes it into the story."""
    me.numbers["calls"] += 1
    given = json.dumps(arguments, ensure_ascii=False)
    me.story.append(f"**{me.name} calls {tool}** `{given}`")


def note_answer(me: Participant, text: str, *, refused: bool) -> None:
    """Writes the answer to a tool call into the story."""
    me.numbers["refused"] += refused
    kind = "Refused" if refused else "Answer"
    me.story.append(f"{kind}:\n\n```\n{text}\n```")
