"""Shows mistakes in one plain sentence."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, override

import typer
from typer.core import TyperGroup


class Commands(TyperGroup):
    """Says what to install if a command needs more than an agent does."""

    @override
    def invoke(self, ctx: typer.Context) -> Any:  # pyright: ignore[reportIncompatibleMethodOverride]
        with needs("server"):
            return super().invoke(ctx)


@contextmanager
def shown() -> Generator[None]:
    """Ends the command with one sentence if the connector reports a mistake.

    Raises:
        typer.Exit: On a `ConnectorError`, `ValueError` or `OSError`.
    """
    from barter.connector.errors import ConnectorError

    try:
        yield
    except (ConnectorError, ValueError, OSError) as error:
        typer.echo(f"Not possible: {error}", err=True)
        raise typer.Exit(1) from error


@contextmanager
def needs(extra: str) -> Generator[None]:
    """For imports that need an optional part of the package.

    They only work if this part was installed too.
    """
    try:
        yield
    except ModuleNotFoundError as error:
        typer.echo(
            f"Not possible: install barter[{extra}] first ({error}).",
            err=True,
        )
        raise typer.Exit(1) from error
