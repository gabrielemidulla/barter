"""What the hash of a template covers."""

import importlib
from pathlib import Path
import sys

import pytest

from barter.server import template_library
from barter.templates.trade import Trade

_TICKET = """
from barter.templates.trade import Trade
from shop_of_this_test import prices


class Ticket(Trade):
    fee = prices.FEE
"""


def test_a_change_in_an_imported_file_changes_the_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = tmp_path / "shop_of_this_test"
    shop.mkdir()
    (shop / "__init__.py").touch()
    (shop / "prices.py").write_text("FEE = 1\n")
    (shop / "ticket.py").write_text(_TICKET)
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    ticket = importlib.import_module("shop_of_this_test.ticket")

    code = template_library.source_of(ticket.Ticket())
    assert "FEE = 1" in code
    assert "class Trade" in code


def test_other_templates_do_not_matter() -> None:
    assert "class PurchaseOrder" not in template_library.source_of(Trade())
