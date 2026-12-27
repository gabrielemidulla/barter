"""Commands for the machine that an agent runs on."""

from pathlib import Path
from typing import Annotated

import typer

from transactor.cli import errors

app = typer.Typer()
_PANEL = "Agent"

Home = Annotated[
    Path,
    typer.Option(
        envvar="TRANSACTOR_HOME", help="The agent's own folder, with its keys."
    ),
]
_HOME = Path("~/.transactor")


@app.command(rich_help_panel=_PANEL)
def join(
    exchange: Annotated[
        str, typer.Argument(help="Such as https://exchange.example")
    ],
    name: Annotated[
        str, typer.Option(help="What others see, if the agent is listed.")
    ],
    *,
    listed: Annotated[
        bool, typer.Option("--listed", help="Let other agents find it.")
    ] = False,
    login_client: Annotated[
        str | None,
        typer.Option(help="If the login provider knows this agent already."),
    ] = None,
    registration_token_file: Annotated[
        Path | None,
        typer.Option(
            help="If the login provider asks for permission to register."
        ),
    ] = None,
    home: Home = _HOME,
) -> None:
    """Create an agent's keys and wait for its owner to add it."""
    from transactor.connector import (
        joining,
        main,
    )
    from transactor.connector.agent_folder import AgentFolder
    from transactor.protocol.api import Label

    file = registration_token_file
    with errors.shown(), main.http_client() as http:
        me = joining.join(
            AgentFolder(home.expanduser()),
            http,
            exchange,
            Label(name),
            listed=listed,
            say=typer.echo,
            permission=None if file is None else file.read_text().strip(),
            login_client=login_client,
        )
        typer.echo(
            f"Done. This agent is {me.id}. It can sign once its owner gives it"
            f" a mandate:\n  transactor give-mandate {me.id} --help"
        )


@app.command(rich_help_panel=_PANEL)
def login_key(home: Home = _HOME) -> None:
    """Show the public login key.

    For a login provider that registers agents by hand.
    """
    import json

    from transactor.connector import login
    from transactor.connector.agent_folder import AgentFolder

    with errors.shown():
        typer.echo(
            json.dumps(
                login.public_login_key(
                    AgentFolder(home.expanduser()).login_key()
                ),
                indent=2,
            )
        )


@app.command(rich_help_panel=_PANEL)
def connect(home: Home = _HOME) -> None:
    """Give an AI model its tools. MCP clients start this command themselves."""
    from transactor.connector import main

    with errors.shown():
        main.connect(home.expanduser())


@app.command(rich_help_panel=_PANEL)
def watch(
    command: Annotated[
        list[str] | None,
        typer.Argument(
            help=(
                "What to run each time, after `--`. Without it, only print a"
                " line."
            )
        ),
    ] = None,
    home: Home = _HOME,
) -> None:
    """Wake the agent when others make it an offer, answer, or write to it."""
    from transactor.connector import main

    with errors.shown():
        main.watch(home.expanduser(), command or [])


@app.command(rich_help_panel=_PANEL)
def replace_key(
    lost: Annotated[
        bool,
        typer.Option(
            "--lost",
            help="The old key is gone or stolen, so the owner confirms.",
        ),
    ] = False,
    home: Home = _HOME,
) -> None:
    """Give the agent a new signing key. Restart its connector afterwards."""
    from transactor.connector import (
        joining,
        main,
    )
    from transactor.connector.agent_folder import AgentFolder

    with errors.shown(), main.http_client() as http:
        folder = AgentFolder(home.expanduser())
        if lost:
            key = joining.replace_lost_key(folder, http, say=typer.echo)
        else:
            key = joining.replace_key(folder, http)
        typer.echo(
            f"Done. The new key is {key}. Restart the connector to use it."
        )
        if lost:
            typer.echo(
                "If someone copied the folder, they can still log in and read"
                " this agent's deals. Ask the login provider to remove its"
                " login too, and join again."
            )


@app.command(rich_help_panel=_PANEL)
def verify(
    file: Path,
    exchange_key: Annotated[
        str | None,
        typer.Option(
            help="The key you trust. By default, the one of this agent."
        ),
    ] = None,
    home: Home = _HOME,
) -> None:
    """Check a receipt, without asking the exchange."""
    from transactor.connector import receipts
    from transactor.connector.agent_folder import AgentFolder
    from transactor.connector.errors import ConnectorError
    from transactor.protocol.ids import KeyId

    with errors.shown():
        trusted = [] if exchange_key is None else [KeyId(exchange_key)]
        if not trusted:
            folder = home.expanduser()
            known = AgentFolder(folder).known() if folder.is_dir() else None
            if known is None:
                raise ConnectorError(
                    "Say which exchange you trust with --exchange-key."
                )
            trusted = [
                key.id for key in (known.exchange_key, *known.later_keys)
            ]
        receipt = receipts.check_file(file, trusted)
        typer.echo(
            f"Genuine. {receipt.envelope.transaction} ended as"
            f" {receipt.outcome}."
        )
        if receipt.simulated:
            typer.echo("This deal was only simulated.")
