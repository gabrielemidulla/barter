"""How the kinds of deal look to the model.

There is a short list, and all about one of them.
"""

from typing import Any, cast

from pydantic import BaseModel, Field

from transactor.protocol.api import TemplateInfo
from transactor.protocol.ids import RoleName, TemplateName


class TemplateSummary(BaseModel):
    """One kind of deal in a list."""

    template: TemplateName
    version: int
    about: str


class TemplateView(TemplateSummary):
    """How to make one kind of deal."""

    whoever_creates_it_is: RoleName
    others: list[RoleName] = Field(
        description="Name an agent for each of these roles."
    )
    needs_link: str | None = Field(
        description="The kind of link to an earlier deal, if needed."
    )
    given_back_with: TemplateName | None = Field(
        description="The kind of deal that reverses it."
    )
    commit_within_seconds: int = Field(
        description=(
            "From the draft to the commit, unless you give"
            " expires_after_seconds. It says nothing about the time after the"
            " commit."
        )
    )
    terms: dict[str, Any] = Field(
        description="A JSON Schema. No other fields are allowed."
    )


def summarise(info: TemplateInfo) -> TemplateSummary:
    """The short form of a kind of deal, for lists."""
    return TemplateSummary(
        template=info.name, version=info.version, about=info.about
    )


def describe(info: TemplateInfo) -> TemplateView:
    """Everything needed to make a deal of this kind."""
    return TemplateView(
        template=info.name,
        version=info.version,
        about=info.about,
        whoever_creates_it_is=info.roles[0],
        others=list(info.roles[1:]),
        needs_link=info.continues,
        given_back_with=info.reversed_by,
        commit_within_seconds=info.expires_after_seconds,
        terms=_shorter(info.terms),
    )


def _shorter(schema: dict[str, Any]) -> dict[str, Any]:
    """Without the parts that only repeat the names of the fields."""
    short: dict[str, Any] = {}
    for key, value in schema.items():
        if key in ("properties", "$defs"):
            fields = cast(dict[str, dict[str, Any]], value)
            short[key] = {
                name: _shorter(field) for name, field in fields.items()
            }
        elif key not in ("title", "additionalProperties"):
            short[key] = (
                _shorter(cast(dict[str, Any], value))
                if isinstance(value, dict)
                else value
            )
    return short
