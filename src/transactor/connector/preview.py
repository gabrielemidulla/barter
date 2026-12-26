"""Reads what a deal would do.

The model sees the whole preview as it was signed. We also have to understand it, because we
point out what the model commits and what cannot be undone. A preview that we do not
understand is neither shown nor signed.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from transactor.connector.problems import DishonestError
from transactor.protocol.amounts import Money
from transactor.protocol.canonical import canonical_json
from transactor.protocol.ids import AgentId


class _Exactly(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Call(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    service: str
    operation: str
    final: bool


class _Commitment(_Exactly):
    agent: AgentId
    amounts: tuple[Money, ...]


class Preview(_Exactly):
    holds: tuple[dict[str, Any], ...]
    calls: tuple[_Call, ...]
    commitments: tuple[_Commitment, ...]
    conditions: tuple[dict[str, Any], ...]

    def committed_by(self, agent: AgentId) -> list[str]:
        return [
            f"{money.amount} {money.currency}"
            for item in self.commitments
            if item.agent == agent
            for money in item.amounts
        ]

    def final_steps(self) -> list[str]:
        return [f"{call.service} {call.operation}" for call in self.calls if call.final]


def read_preview(preview: dict[str, JsonValue]) -> Preview:
    try:
        return Preview.model_validate_json(canonical_json(preview))
    except (ValidationError, ValueError) as error:
        raise DishonestError(
            "This connector does not understand what the deal would do. It may need an update."
        ) from error
