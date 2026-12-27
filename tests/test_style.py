"""What no linter checks. See `AGENTS.md`."""

import ast
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).parents[1]
_OURS = ("transactor", "tests", "evals", "examples")
_ALLOWED = {
    # The command itself, which the tests run.
    ("transactor.cli", "app"),
}


def _functions_imported_by_name(file: pathlib.Path) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(file.read_text())):
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        if node.module.split(".")[0] not in _OURS:
            continue
        folder = (
            _ROOT / "src" if node.module.startswith("transactor") else _ROOT
        )
        package = folder.joinpath(*node.module.split("."))
        for name in (alias.name for alias in node.names):
            is_module = (package / f"{name}.py").exists() or (
                package / name
            ).is_dir()
            if name[0].islower() and not is_module:
                found.append(f"{node.module}.{name}")
    return [
        each for each in found if tuple(each.rsplit(".", 1)) not in _ALLOWED
    ]


@pytest.mark.parametrize("folder", ["src", "tests", "examples"])
def test_functions_are_called_through_their_module(folder: str) -> None:
    found = {
        str(file.relative_to(_ROOT)): names
        for file in (_ROOT / folder).rglob("*.py")
        # pytest finds fixtures only by their name.
        if file.name != "conftest.py"
        and (names := _functions_imported_by_name(file))
    }
    assert found == {}


def test_no_formatter_broke_the_code_in_the_documentation() -> None:
    # Then the website would show this line instead of the file, silently.
    for page in (_ROOT / "docs").rglob("*.md"):
        assert "--8 <" not in page.read_text(), page
