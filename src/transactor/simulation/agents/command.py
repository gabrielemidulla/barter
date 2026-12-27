"""Lets any program that speaks MCP act for an agent.

That can be Claude Code, Codex, or a script around LangGraph or another
framework. The program finds the tools of its agent at a local address.
"""

from collections.abc import Generator
from contextlib import contextmanager
import contextvars
from dataclasses import dataclass, field
import json
import os
import subprocess
import tempfile
import threading
import time
from typing import override
from uuid import UUID, uuid4

import uvicorn

from transactor.connector.tools import server as tools_server
from transactor.simulation.agents import tasks
from transactor.simulation.agents.tasks import TaskAgent
from transactor.simulation.engine import Participant


@dataclass(kw_only=True)
class CommandAgent(TaskAgent):
    """Runs a command for every turn, and waits until it ends.

    In each argument, these words are replaced:

    - `{message}`: What the owner says.
    - `{role}`: Who the agent is and how it should work, for a system prompt.
    - `{url}`: Where the MCP server of this agent is.
    - `{mcp_config}`: The same as the JSON that many clients read.
    - `{session}`: A UUID that stays the same, to go on with a conversation.

    Attributes:
        command: The program and its arguments.
        command_again: From the second turn on. Nothing means the same command.
        longest_turn: In real seconds. Then the program is stopped.
    """

    command: list[str]
    command_again: list[str] = field(default_factory=list[str])
    longest_turn: float = 600
    _session: UUID = field(default_factory=uuid4, init=False)

    @override
    def think(self, me: Participant, message: str) -> None:
        first = me.numbers["turns"] == 1
        command = self.command if first else self.command_again or self.command
        with _serve(me) as url:
            config = {
                "mcpServers": {"transactor": {"type": "http", "url": url}}
            }
            words = {
                "{message}": message,
                "{role}": tasks.ROLE.format(name=me.name),
                "{url}": url,
                "{mcp_config}": json.dumps(config),
                "{session}": str(self._session),
            }
            # An empty folder, so that the program finds nothing of ours.
            with tempfile.TemporaryDirectory() as folder:
                try:
                    done = subprocess.run(  # noqa: S603, the user's own command
                        [_fill(argument, words) for argument in command],
                        cwd=folder,
                        env=self.environment() | {"TRANSACTOR_MCP_URL": url},
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=self.longest_turn,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    me.numbers["stopped"] += 1
                    me.story.append("Stopped: the turn took too long.")
                    return
        if done.returncode != 0:
            me.numbers["stopped"] += 1
            me.story.append(f"Failed:\n\n```\n{done.stderr.strip()}\n```")
        if output := done.stdout.strip():
            self.write_down(me, output)

    def environment(self) -> dict[str, str]:
        """The environment variables of the program."""
        return dict(os.environ)

    def write_down(self, me: Participant, output: str) -> None:
        """Puts what the program printed into the story."""
        me.story.append(f"**{me.name}:** {output}")


def _fill(argument: str, words: dict[str, str]) -> str:
    # Only whole words, so that a message with braces stays as it is.
    for word, value in words.items():
        if argument == word:
            return value
    return argument


@contextmanager
def _serve(me: Participant) -> Generator[str]:
    """The MCP server of this agent, on a free local port."""
    server = uvicorn.Server(
        uvicorn.Config(
            tools_server.build_server(me.agent).streamable_http_app(),
            host="127.0.0.1",
            port=0,
            log_level="error",
        )
    )
    # In the same context, so that traces show the tool calls inside this turn.
    context = contextvars.copy_context()
    thread = threading.Thread(target=context.run, args=(server.run,))
    thread.start()
    try:
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("the MCP server of an agent did not start")
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join()
