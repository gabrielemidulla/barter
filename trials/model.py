"""One AI model with its own connector. It has the Transactor tools and nothing else."""

import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

_PREFIX = "mcp__transactor__"
_READS = {
    "list_templates",
    "list_agents",
    "list_balances",
    "list_transactions",
    "preview_transaction",
    "get_receipt",
}
_ROLE = """\
You are {name}, an agent that acts for a company. Messages come from its owner.
You do your work with the transactor tools. You cannot talk to other agents in any other way.
If you have to wait for someone, end your turn: you are woken again later.
End each turn with a short, exact report to your owner."""


@dataclass
class Model:
    """Runs the `claude` command, which speaks JSON lines and starts the real connector."""

    name: str
    home: Path
    kind: str
    dollars: float
    calls: Counter[str] = field(default_factory=Counter[str])
    mistakes: list[str] = field(default_factory=list[str])
    """Tool calls that were refused, with the reason that the model saw."""
    transcript: list[str] = field(default_factory=list[str])
    said: str = ""
    cost: float = 0

    def __enter__(self) -> Self:
        connector = {
            "command": str(Path(sys.executable).with_name("transactor")),
            "args": ["connect"],
            "env": {"TRANSACTOR_HOME": str(self.home)},
        }
        folder = self.home.with_name(f"{self.home.name}-empty")
        folder.mkdir(exist_ok=True)
        command = ["claude", "-p", "--verbose", "--restricted", "--strict-mcp-config"]
        command += ["--input-format", "stream-json", "--output-format", "stream-json"]
        command += ["--mcp-config", json.dumps({"mcpServers": {"transactor": connector}})]
        command += ["--tools", "", "--allowedTools", "mcp__transactor"]
        command += ["--disable-slash-commands", "--no-session-persistence"]
        command += ["--model", self.kind, "--max-budget-usd", str(self.dollars)]
        command += ["--system-prompt", _ROLE.format(name=self.name)]
        # A session that started us must not hear from the agents.
        hidden = ("CLAUDE_CODE_MESSAGING", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_HOST_SESSION")
        self._process = subprocess.Popen(  # noqa: S603
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            cwd=folder,
            env={k: v for k, v in os.environ.items() if not k.startswith(hidden)},
        )
        return self

    def __exit__(self, *_: object) -> None:
        assert self._process.stdin is not None  # noqa: S101
        self._process.stdin.close()
        try:
            self._process.wait(20)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()

    def tell(self, message: str) -> bool:
        """The model works until it ends its turn. Returns whether it changed anything."""
        self.transcript.append(f"## Owner to {self.name}\n\n{message}")
        content = {"role": "user", "content": message}
        assert self._process.stdin is not None  # noqa: S101
        assert self._process.stdout is not None  # noqa: S101
        self._process.stdin.write(json.dumps({"type": "user", "message": content}) + "\n")
        self._process.stdin.flush()
        before = self._changes()
        for line in self._process.stdout:
            event = json.loads(line)
            if event["type"] == "system" and event.get("subtype") == "init":
                self._check_tools(event)
            if event["type"] in ("assistant", "user"):
                self._note(event["message"]["content"])
            if event["type"] == "result":
                self.cost = event["total_cost_usd"]
                self.said = event.get("result", "")
                if event["is_error"]:
                    raise RuntimeError(f"{self.name} stopped: {event['subtype']} {self.said}")
                return self._changes() > before
        raise RuntimeError(f"{self.name} ended without an answer")

    def _changes(self) -> int:
        """Trying again and again without success is not progress."""
        tried = sum(count for tool, count in self.calls.items() if tool not in _READS)
        return tried - len(self.mistakes)

    def _check_tools(self, event: dict[str, Any]) -> None:
        others = [tool for tool in event["tools"] if not tool.startswith(_PREFIX)]
        if others or not event["tools"]:
            raise RuntimeError(f"{self.name} should have only our tools, but has {event['tools']}")

    def _note(self, content: str | list[dict[str, Any]]) -> None:
        if isinstance(content, str):
            return
        for part in content:
            match part["type"]:
                case "text":
                    self.transcript.append(f"**{self.name}:** {part['text']}")
                case "tool_use":
                    tool = part["name"].removeprefix(_PREFIX)
                    self.calls[tool] += 1
                    given = json.dumps(part["input"], ensure_ascii=False)
                    self.transcript.append(f"**{self.name} calls {tool}** `{given}`")
                case "tool_result":
                    text = _text(part["content"])
                    if part.get("is_error"):
                        self.mistakes.append(text)
                    kind = "Refused" if part.get("is_error") else "Answer"
                    self.transcript.append(f"{kind}:\n\n```\n{text}\n```")
                case _:
                    pass


def _text(content: str | list[dict[str, Any]]) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(part.get("text", "") for part in content)
