"""Lets an AI model act for an agent.

Pydantic AI talks to the model, so every provider that it knows works.
"""

from dataclasses import dataclass, field
from functools import partial
from typing import Any, override

from pydantic_ai import Agent, Tool, capture_run_messages
from pydantic_ai.exceptions import ToolFailed, UsageLimitExceeded, UserError
from pydantic_ai.messages import (
    ModelMessage,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from barter.connector.toolbox import Toolbox
from barter.simulation.agents import tasks
from barter.simulation.agents.tasks import TaskAgent
from barter.simulation.engine import Participant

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
        usage, stopped = RunUsage(), ""
        with capture_run_messages() as messages:
            try:
                agent.run_sync(
                    message,
                    message_history=self._history,
                    usage=usage,
                    usage_limits=UsageLimits(request_limit=self.most_requests),
                )
            except UsageLimitExceeded as error:
                stopped = f"Stopped: {error}"
            except UserError as error:  # Such as a missing key.
                raise ValueError(f"cannot use {self.model}: {error}") from error
        new = messages[len(self._history) :]
        self._history = list(messages)
        me.numbers["input-tokens"] += usage.input_tokens
        me.numbers["cached-tokens"] += usage.cache_read_tokens
        me.numbers["output-tokens"] += usage.output_tokens
        if usage.cost is not None:
            me.numbers["dollars"] += float(usage.cost)
        for each in new:
            _write_down(me, each)
        if stopped:
            me.numbers["stopped"] += 1
            me.story.append(stopped)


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
                tasks.note_call(me, part.tool_name, part.args_as_dict())
            case ToolReturnPart():
                tasks.note_answer(
                    me,
                    part.model_response_str(),
                    refused=part.outcome == "failed",
                )
            case _:
                pass
