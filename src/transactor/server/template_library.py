"""The templates installed on this server."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
import inspect
import sys
from typing import Any, Self

from transactor.core import template as core_template
from transactor.core.template import Template
from transactor.protocol.canonical import Digest
from transactor.protocol.ids import ServiceName, TemplateName

ENTRY_POINT = "transactor.templates"


@dataclass(frozen=True, slots=True)
class Installed:
    """A template on this server.

    Attributes:
        hash: Covers the template's code and the addresses of its services.
        missing: Services it calls that this exchange is not connected to.
    """

    template: Template[Any]
    hash: Digest
    missing: tuple[ServiceName, ...] = ()


class Library:
    """All installed templates, by name and version."""

    def __init__(
        self,
        templates: Iterable[Template[Any]],
        addresses: Mapping[ServiceName, str],
    ) -> None:
        self._installed: dict[tuple[TemplateName, int], Installed] = {}
        for template in templates:
            key = (template.name, template.version)
            if key in self._installed:
                raise ValueError(
                    f"two templates are called {key[0]} version {key[1]}"
                )
            missing = tuple(
                name for name in template.services if name not in addresses
            )
            hashed = core_template.template_hash(
                template, source_of(template), addresses
            )
            self._installed[key] = Installed(template, hashed, missing)

    @classmethod
    def from_plugins(
        cls, names: Iterable[str], addresses: Mapping[ServiceName, str]
    ) -> Self:
        """Load the named templates from installed packages.

        Raises:
            ValueError: A name is not installed, or two templates have the same
                name and version.
        """
        return cls(installed(names), addresses)

    def get(self, name: TemplateName, version: int) -> Installed | None:
        """The template with this name and version, or None."""
        return self._installed.get((name, version))

    def __iter__(self) -> Any:
        return iter(self._installed.values())


def installed(names: Iterable[str] | None = None) -> list[Template[Any]]:
    """The named templates, or all of them, from installed packages.

    Each package announces its template classes through a Python entry point.

    Raises:
        ValueError: A name is not installed.
    """
    points = {point.name: point for point in entry_points(group=ENTRY_POINT)}
    chosen = sorted(points) if names is None else list(names)
    if missing := set(chosen) - points.keys():
        raise ValueError(
            f"these templates are not installed: {', '.join(sorted(missing))}"
        )
    return [points[name].load()() for name in chosen]


def source_of(template: Template[Any]) -> str:
    """The code of every file that defines the template.

    Also the files of everything it inherits from, and of its terms. Python,
    Pydantic and our own core and protocol are left out.
    """
    modules = {
        kind.__module__
        for kind in (*type(template).__mro__, *template.terms.__mro__)
        if kind.__module__.partition(".")[0]
        not in {"builtins", "abc", "typing", "pydantic"}
        and not kind.__module__.startswith("transactor.core.")
        and not kind.__module__.startswith("transactor.protocol.")
    }
    return "\n".join(
        f"# {name}\n{inspect.getsource(sys.modules[name])}"
        for name in sorted(modules)
    )
