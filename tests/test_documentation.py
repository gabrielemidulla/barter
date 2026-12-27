"""What the documentation leaves out or gets wrong."""

import pathlib

import pytest
import typer

from barter import cli
from barter.server.settings import ServerSettings, WorkerSettings

_DOCS = pathlib.Path(__file__).parents[1] / "docs"
_EXAMPLE = _DOCS.parent / "infra/production/exchange.example.yaml"


def _commands() -> list[str]:
    group = typer.main.get_command(cli.app)
    return sorted(group.commands)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownArgumentType, reportUnknownMemberType]


def test_every_command_is_described() -> None:
    page = (_DOCS / "reference/commands.md").read_text()
    assert [name for name in _commands() if f"`{name}`" not in page] == []


def test_every_setting_is_described() -> None:
    page = (_DOCS / "reference/settings.md").read_text()
    example = _EXAMPLE.read_text()
    fields = ServerSettings.model_fields | WorkerSettings.model_fields
    for name, field in fields.items():
        assert f"`{name}`" in page or f"\n{name}:" in example, name
        if f"`{name}`" in page and isinstance(field.default, int | str):
            shown = (
                f"{field.default:,}"
                if type(field.default) is int
                else str(field.default).lower()
            )
            row = next(
                line for line in page.splitlines() if f"| `{name}` |" in line
            )
            assert shown in row.split("|")[2], row


@pytest.mark.parametrize("listing", ["docs/llms.txt", "zensical.toml"])
def test_every_page_is_listed(listing: str) -> None:
    text = (_DOCS.parent / listing).read_text()
    for page in _DOCS.rglob("*.md"):
        name = str(page.relative_to(_DOCS).with_suffix(""))
        if listing.endswith("toml"):
            assert f'"{name}.md"' in text, name
        elif name != "index":
            assert f"/{name}/)" in text, name


def test_no_formatter_broke_the_code() -> None:
    # Then the website would show this line instead of the file, silently.
    for page in _DOCS.rglob("*.md"):
        assert "--8 <" not in page.read_text(), page
