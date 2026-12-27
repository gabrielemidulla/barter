"""The tools of one agent as plain data and one function.

Every framework for agents can use this: give the model the name, description
and schema of each tool, and pass what it calls to `Toolbox.call`. An MCP client
does not need it, because `transactor connect` offers the same tools.
"""

import asyncio
from dataclasses import dataclass
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, Tool

from transactor.connector.agent import Agent
from transactor.connector.tools import server


@dataclass(frozen=True, slots=True)
class ToolAnswer:
    """What the model reads after a call.

    Attributes:
        refused: The call did nothing, and the text says why.
    """

    text: str
    refused: bool = False


class Toolbox:
    """What a model needs to act for one agent.

    Attributes:
        server: The MCP server with the same tools.
        instructions: How the tools belong together. Goes into the system
            prompt.
        tools: Their names, descriptions and JSON schemas.
    """

    def __init__(self, agent: Agent) -> None:
        self.server = server.build_server(agent)
        self.instructions = self.server.instructions or ""
        self.tools: tuple[Tool, ...] = tuple(
            asyncio.run(self.server.list_tools())
        )

    def call(self, name: str, arguments: dict[str, Any]) -> ToolAnswer:
        """Run one tool. A mistake becomes an answer that the model can read.

        Use a thread if an event loop is already running.
        """
        try:
            result = asyncio.run(self.server.call_tool(name, arguments))
        except ToolError as error:
            return ToolAnswer(str(error), refused=True)
        content = result.content if isinstance(result, CallToolResult) else []
        return ToolAnswer(
            "\n".join(
                part.text for part in content if isinstance(part, TextContent)
            )
        )
