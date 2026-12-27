"""Lets Claude Code act for an agent, with the login that it already has."""

from dataclasses import dataclass, field
import json
import os
from typing import Any, override

from transactor.simulation.agents import tasks
from transactor.simulation.agents.command import CommandAgent
from transactor.simulation.engine import Participant

_WITH_TOOLS_ONLY = [
    "claude",
    "-p",
    "{message}",
    "--output-format=stream-json",
    "--verbose",
    "--restricted",
    "--strict-mcp-config",
    "--mcp-config",
    "{mcp_config}",
    "--tools",
    "",
    "--allowedTools",
    "mcp__transactor",
    "--disable-slash-commands",
    "--system-prompt",
    "{role}",
]
# A session that started this simulation must not hear from its agents.
_HIDDEN = (
    "CLAUDE_CODE_MESSAGING",
    "CLAUDE_CODE_SESSION",
    "CLAUDE_CODE_HOST_SESSION",
)


@dataclass(kw_only=True)
class ClaudeCode(CommandAgent):
    """The `claude` command with the tools of its agent, and nothing else.

    Attributes:
        model: Such as haiku or claude-opus-5-6.
    """

    command: list[str] = field(default_factory=list[str], init=False)
    model: str

    def __post_init__(self) -> None:
        """Fills in the command from the model."""
        command = [*_WITH_TOOLS_ONLY, "--model", self.model]
        self.command = [*command, "--session-id", "{session}"]
        self.command_again = [*command, "--resume", "{session}"]

    @override
    def environment(self) -> dict[str, str]:
        return {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(_HIDDEN)
        }

    @override
    def write_down(self, me: Participant, output: str) -> None:
        for line in output.splitlines():
            event = json.loads(line)
            if event["type"] in ("assistant", "user"):
                _write_message(me, event["message"]["content"])
            elif event["type"] == "result":
                _count(me, event)


def _write_message(
    me: Participant, content: str | list[dict[str, Any]]
) -> None:
    if isinstance(content, str):
        return
    for part in content:
        match part["type"]:
            case "text":
                me.story.append(f"**{me.name}:** {part['text']}")
            case "tool_use":
                tool = part["name"].removeprefix("mcp__transactor__")
                tasks.note_call(me, tool, part["input"])
            case "tool_result":
                answer = part["content"]
                if not isinstance(answer, str):
                    answer = "\n".join(each.get("text", "") for each in answer)
                refused = part.get("is_error", False)
                tasks.note_answer(me, answer, refused=refused)
            case _:
                pass


def _count(me: Participant, result: dict[str, Any]) -> None:
    usage = result["usage"]
    cached = usage["cache_read_input_tokens"]
    new = usage["input_tokens"] + usage["cache_creation_input_tokens"]
    me.numbers["dollars"] += result["total_cost_usd"]
    me.numbers["cached-tokens"] += cached
    me.numbers["input-tokens"] += new + cached
    me.numbers["output-tokens"] += usage["output_tokens"]
