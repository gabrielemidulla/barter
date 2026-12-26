"""The templates installed on this server."""

import inspect
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any, Self

from transactor.core.template import Template, template_hash
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import ServiceName, TemplateName

ENTRY_POINT = "transactor.templates"


@dataclass(frozen=True, slots=True)
class Installed:
    template: Template[Any]
    hash: Digest


class Library:
    def __init__(
        self, templates: Iterable[Template[Any]], addresses: Mapping[ServiceName, str]
    ) -> None:
        self._installed: dict[tuple[TemplateName, int], Installed] = {}
        for template in templates:
            key = (template.name, template.version)
            if key in self._installed:
                raise ValueError(f"two templates are called {key[0]} version {key[1]}")
            hashed = template_hash(template, source_of(template), addresses)
            self._installed[key] = Installed(template, hashed)

    @classmethod
    def from_plugins(cls, addresses: Mapping[ServiceName, str]) -> Self:
        """Each package announces its template classes through a Python entry point."""
        found = (point.load() for point in entry_points(group=ENTRY_POINT))
        return cls([kind() for kind in found], addresses)

    def get(self, name: TemplateName, version: int) -> Installed | None:
        return self._installed.get((name, version))

    def __iter__(self) -> Any:
        return iter(self._installed.values())


def source_of(template: Template[Any]) -> str:
    """The code of every file that defines the template or something it inherits from."""
    modules = {
        kind.__module__
        for kind in (*type(template).__mro__, *template.terms.__mro__)
        if kind.__module__.partition(".")[0] not in {"builtins", "abc", "typing", "pydantic"}
        and not kind.__module__.startswith("transactor.core.")
        and not kind.__module__.startswith("transactor.protocol.")
    }
    return "\n".join(
        f"# {name}\n{inspect.getsource(sys.modules[name])}" for name in sorted(modules)
    )
