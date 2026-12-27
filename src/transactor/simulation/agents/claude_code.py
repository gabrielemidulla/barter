"""Lets Claude Code act for an agent, with the login that it already has."""

from dataclasses import dataclass, field
import json
import os
from typing import override

from transactor.simulation.agents.command import CommandAgent
from transactor.simulation.engine import Participant

_WITH_TOOLS_ONLY = [
    "claude",
    "-p",
    "{message}",
    "--output-format=json",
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
        try:
            result = json.loads(output)
        except ValueError:
            super().write_down(me, output)
            return
        super().write_down(me, str(result.get("result", "")))
        usage = result.get("usage", {})
        me.numbers["dollars"] += result.get("total_cost_usd", 0)
        me.numbers["cached-tokens"] += usage.get("cache_read_input_tokens", 0)
        me.numbers["output-tokens"] += usage.get("output_tokens", 0)
        me.numbers["input-tokens"] += (
            usage.get("input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
        )
