"""Lets an AI model act for an agent.

Pydantic AI talks to the model, so every provider that it knows works.
"""

from dataclasses import dataclass, field
from functools import partial
import json
from typing import Any, override

from pydantic_ai import Agent, Tool
from pydantic_ai.exceptions import ToolFailed, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits

from transactor.connector.toolbox import Toolbox
from transactor.simulation.agents import tasks
from transactor.simulation.agents.tasks import TaskAgent
from transactor.simulation.engine import Participant

Agent.instrument_all()  # Does nothing until traces are sent somewhere.


@dataclass(kw_only=True)
class ModelAgent(TaskAgent):
    """One model with the tools of its agent, and nothing else.

    Attributes:
        model: Such as anthropic:claude-haiku-5-5. The key of the provider comes
            from its usual environment variable.
        most_requests: How often one turn may ask the model.
    """

    model: str
    most_requests: int = 40
    _history: list[ModelMessage] = field(
        default_factory=list[ModelMessage], init=False
    )

    def connect(self) -> Model | str:
        """The model to ask. Tests put a pretend one here."""
        return self.model

    @override
    def think(self, me: Participant, message: str) -> None:
        role = tasks.ROLE.format(name=me.name)
        agent = Agent(
            self.connect(),
            name=me.name,
            instructions=f"{role}\n\n{me.toolbox.instructions}",
            tools=[
                Tool[object].from_schema(
                    partial(_call, me.toolbox, tool.name),
                    tool.name,
                    tool.description,
                    tool.input_schema,
                    sequential=True,
                )
                for tool in me.toolbox.tools
            ],
            # The tools and the conversation so far are the same every time.
            model_settings=ModelSettings(cache=True),
        )
        try:
            result = agent.run_sync(
                message,
                message_history=self._history,
                usage_limits=UsageLimits(request_limit=self.most_requests),
            )
        except UsageLimitExceeded as error:
            me.numbers["stopped"] += 1
            me.story.append(f"Stopped: {error}")
            return
        self._history = result.all_messages()
        usage = result.usage
        me.numbers["input-tokens"] += usage.input_tokens
        me.numbers["cached-tokens"] += usage.cache_read_tokens
        me.numbers["output-tokens"] += usage.output_tokens
        if usage.cost is not None:
            me.numbers["dollars"] += float(usage.cost)
        for each in result.new_messages():
            _write_down(me, each)


def _call(toolbox: Toolbox, name: str, **arguments: Any) -> str:
    answer = toolbox.call(name, arguments)
    if answer.refused:
        raise ToolFailed(answer.text)
    return answer.text


def _write_down(me: Participant, message: ModelMessage) -> None:
    for part in message.parts:
        match part:
            case TextPart():
                me.story.append(f"**{me.name}:** {part.content}")
            case ToolCallPart():
                me.numbers["calls"] += 1
                given = json.dumps(part.args_as_dict(), ensure_ascii=False)
                me.story.append(
                    f"**{me.name} calls {part.tool_name}** `{given}`"
                )
            case ToolReturnPart():
                refused = part.outcome == "failed"
                me.numbers["refused"] += refused
                me.story.append(
                    f"{'Refused' if refused else 'Answer'}:\n\n"
                    f"```\n{part.model_response_str()}\n```"
                )
            case _:
                pass
