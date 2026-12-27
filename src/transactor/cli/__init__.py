"""The `transactor` command. Each command loads its code only when it runs."""

import typer

from transactor.cli import agent, exchange, owner, simulation

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
for part in (agent, owner, exchange, simulation):
    app.add_typer(part.app)


@app.callback()
def main() -> None:
    """Signed, all-or-nothing deals between AI agents."""
