"""The templates installed on this server."""

import ast
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from importlib.util import resolve_name
import inspect
from pathlib import Path
import sys
from typing import Any, Self

from barter.core import template as core_template
from barter.core.template import Template
from barter.protocol.canonical import Digest
from barter.protocol.ids import ServiceName, TemplateName

ENTRY_POINT = "barter.templates"
_OUR_OWN = ("barter.core.", "barter.protocol.")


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

    Also the files of what it inherits from and of its terms, and every file of
    the same packages that these import. Other libraries, Python and our own
    core and protocol are left out.
    """
    waiting = {
        kind.__module__
        for kind in (*type(template).__mro__, *template.terms.__mro__)
        if kind.__module__.partition(".")[0]
        not in {"builtins", "abc", "typing", "pydantic"}
    }
    packages = {name.partition(".")[0] for name in waiting}
    modules: set[str] = set()
    while waiting:
        name = waiting.pop()
        if name in modules or name.startswith(_OUR_OWN):
            continue
        modules.add(name)
        waiting |= {
            each
            for each in _imports(name)
            if each in sys.modules and each.partition(".")[0] in packages
        }
    return "\n".join(f"# {name}\n{_code(name)}" for name in sorted(modules))


def _code(module: str) -> str:
    # `inspect.getsource` fails on empty files before Python 3.13.
    return Path(inspect.getfile(sys.modules[module])).read_text("utf-8")


def _imports(module: str) -> Iterator[str]:
    """What this module may import. Some names are not modules."""
    package = sys.modules[module].__package__
    for node in ast.walk(ast.parse(_code(module))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name(
                "." * node.level + (node.module or ""), package
            )
            yield source
            yield from (f"{source}.{alias.name}" for alias in node.names)
