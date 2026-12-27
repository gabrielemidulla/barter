"""Joining, and the files with the keys."""

from pathlib import Path
import stat

import httpx2
import pytest

from barter.connector import joining, login
from barter.connector.agent_folder import AgentFolder
from barter.connector.errors import ConnectorError, ExchangeError
from barter.protocol.api import Label, RequestId
from barter.protocol.changes import ReplaceLostKey, Revoke
from barter.protocol.ids import RoleName, TemplateName
from barter.protocol.keys import PrivateKey
from tests.connector import helpers
from tests.connector.helpers import ORDER, Machine
from tests.server import helpers as server_helpers
from tests.server.helpers import World


def test_only_the_owner_of_the_folder_can_read_it(
    world: World, tmp_path: Path
) -> None:
    machine = helpers.join(world, tmp_path, "atlas")
    folder = machine.home.folder
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    files = [file for file in folder.rglob("*") if file.is_file()]
    assert {file.name for file in files} == {
        "agent.json",
        "signing-key.json",
        "login-key.json",
        "my-keys.txt",
    }
    for file in files:
        assert stat.S_IMODE(file.stat().st_mode) == 0o600


def test_the_current_key_is_ours_even_if_the_list_lost_it(
    tmp_path: Path,
) -> None:
    home = AgentFolder(tmp_path / "agent")
    key = home.first_signing_key()
    (home.folder / "my-keys.txt").write_text("")
    assert home.my_keys() == {key.public.id}


def test_copies_that_someone_made_are_not_our_deals(tmp_path: Path) -> None:
    home = AgentFolder(tmp_path / "agent")
    for part in ("deals", "receipts"):
        (home.folder / part / "txn_1 (copy).json").write_text("{}")
    assert [*home.open_deals(), *home.receipts()] == []


@pytest.mark.parametrize("name", ["", "signing-key.json", "login-key.json"])
def test_a_folder_that_others_can_open_is_refused(
    world: World, tmp_path: Path, name: str
) -> None:
    machine = helpers.join(world, tmp_path, "atlas")
    (machine.home.folder / name).chmod(0o755 if name == "" else 0o640)
    with pytest.raises(ConnectorError, match="chmod"):
        Machine(AgentFolder(machine.home.folder), machine.owner, "atlas").open()


@pytest.mark.parametrize("name", ["signing-key.json", "login-key.json"])
def test_a_damaged_or_missing_key_is_not_replaced_silently(
    world: World, tmp_path: Path, name: str
) -> None:
    machine = helpers.join(world, tmp_path, "atlas")
    file = machine.home.folder / name
    file.write_text("{")
    with pytest.raises(ConnectorError, match="damaged"):
        machine.open()
    assert file.read_text() == "{"
    if name == "signing-key.json":
        file.unlink()
        with pytest.raises(ConnectorError, match="--lost"):
            machine.open()
        assert not file.exists()


def test_joining_can_be_interrupted(world: World, tmp_path: Path) -> None:
    owner = world.principal("atlas-owner")
    machine = Machine(AgentFolder(tmp_path / "atlas"), owner, "atlas")
    url = str(world.http.base_url).rstrip("/")
    said: list[str] = []

    def attempt() -> None:
        joining.join(
            machine.home,
            machine.http,
            url,
            Label("atlas"),
            listed=False,
            say=said.append,
            wait_seconds=0.1,
        )

    with pytest.raises(ConnectorError, match="in time"):
        attempt()
    key = machine.home.signing_key().public
    with pytest.raises(ConnectorError, match="has not added"):
        machine.open()
    # The owner is slow, and confirms the first link after the agent gave up.
    server_helpers.ok(owner.confirm(helpers.change_in(said[0])))
    attempt()
    assert len(said) == 1
    assert machine.home.signing_key().public == key
    assert machine.open().me.principal == owner.id
    assert len(world.login_provider.clients) == 1


def test_one_folder_belongs_to_one_exchange(
    world: World, tmp_path: Path
) -> None:
    machine = helpers.join(world, tmp_path, "atlas")
    with pytest.raises(ConnectorError, match="another --home"):
        joining.join(
            machine.home,
            machine.http,
            "https://other.example",
            Label("atlas"),
            listed=False,
            say=print,
        )


def test_an_agent_can_be_registered_by_hand(
    world: World, tmp_path: Path
) -> None:
    owner = world.principal("atlas-owner")
    home = AgentFolder(tmp_path / "atlas")
    shown = login.public_login_key(home.login_key())
    assert "d" not in shown["keys"][0]
    world.login_provider.clients["by-hand"] = {"jwks": shown}
    machine = Machine(home, owner, "atlas")
    me = joining.join(
        home,
        machine.http,
        str(world.http.base_url),
        Label("atlas"),
        listed=False,
        say=lambda text: (
            server_helpers.ok(owner.confirm(helpers.change_in(text))) and None
        ),
        login_client="by-hand",
    )
    assert me.principal == owner.id
    assert set(world.login_provider.clients) == {"by-hand"}


def test_a_login_provider_that_says_no(world: World, tmp_path: Path) -> None:
    machine = Machine(
        AgentFolder(tmp_path / "atlas"), world.principal("o"), "atlas"
    )

    def attempt() -> None:
        url = str(world.http.base_url)
        joining.join(
            machine.home,
            machine.http,
            url,
            Label("a"),
            listed=False,
            say=print,
            wait_seconds=0.1,
        )

    machine.wire.change = lambda request, answer: (
        httpx2.Response(429) if request.url.path == "/login/clients" else answer
    )
    with pytest.raises(ConnectorError, match="busy"):
        attempt()
    machine.wire.change = lambda request, answer: (
        httpx2.Response(403) if request.url.path == "/login/clients" else answer
    )
    with pytest.raises(ConnectorError, match="--login-client"):
        attempt()
    described = {
        "issuer": "https://evil.example",
        "token_endpoint": "https://evil.example/t",
    }
    machine.wire.change = lambda request, answer: (
        httpx2.Response(200, json=described)
        if "well-known" in request.url.path
        else answer
    )
    with pytest.raises(ConnectorError, match="different one"):
        attempt()


@pytest.mark.parametrize(
    "url",
    [
        "http://exchange.example",
        "http://localhost.example",
        "ftp://localhost",
        "https://user:secret@exchange.example",
        "exchange.example",
        "https://exchange.example/?a=b",
        "https://exchange.example:port",
        "",
    ],
)
def test_unsafe_addresses_are_refused(url: str) -> None:
    with pytest.raises(ConnectorError):
        login.check_address(url)


def test_safe_addresses() -> None:
    for url in (
        "https://a.example/x",
        "http://localhost:80",
        "http://127.0.0.1",
        "http://[::1]:1",
    ):
        assert login.check_address(url + "/") == url


def test_a_routine_key_change_survives_a_crash(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    order = (
        TemplateName("purchase-order"),
        ORDER,
        {RoleName("seller"): seller.id},
    )
    deal = atlas.create(RequestId("r"), *order)
    atlas.propose(deal.transaction, deal.hash)
    old = buyer.home.signing_key().public

    def crash(_: AgentFolder) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(AgentFolder, "use_next_signing_key", crash)
        with pytest.raises(KeyboardInterrupt):
            joining.replace_key(buyer.home, buyer.http)
    assert buyer.home.signing_key().public == old
    new = joining.replace_key(buyer.home, buyer.http)
    assert buyer.home.signing_key().public.id == new != old.id
    assert not (buyer.home.folder / "next-signing-key.json").exists()

    # The open deal goes on, and the new key signs the rest.
    nova = seller.open()
    nova.look(deal.transaction)
    nova.accept(deal.transaction, deal.hash)
    atlas = buyer.open()
    atlas.look(deal.transaction)
    assert atlas.back_out(deal.transaction, deal.hash).state == "cancelled"


@pytest.mark.parametrize("gone", [True, False])
def test_a_lost_or_stolen_key_is_replaced_by_the_owner_only(
    world: World, tmp_path: Path, gone: bool
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    order = (
        TemplateName("purchase-order"),
        ORDER,
        {RoleName("seller"): seller.id},
    )
    deal = atlas.create(RequestId("r"), *order)
    atlas.propose(deal.transaction, deal.hash)
    if gone:
        (buyer.home.folder / "signing-key.json").unlink()

    with pytest.raises(ConnectorError, match="in time"):
        joining.replace_lost_key(
            buyer.home, buyer.http, say=print, wait_seconds=0.2
        )
    # Without the owner nothing has changed, even though the old key was still
    # there.
    assert atlas.look(deal.transaction).state == "proposed"

    def confirm(text: str) -> None:
        change = helpers.change_in(text)
        assert isinstance(change, ReplaceLostKey)
        assert change.key.id in text
        server_helpers.ok(buyer.owner.confirm(change))

    new = joining.replace_lost_key(
        buyer.home, buyer.http, say=confirm, wait_seconds=10
    )
    assert buyer.home.signing_key().public.id == new
    assert buyer.open().look(deal.transaction).state == "cancelled"
    helpers.give_mandate(world, buyer)
    atlas = buyer.open()
    again = atlas.create(RequestId("r2"), *order)
    assert atlas.propose(again.transaction, again.hash).state == "proposed"


def test_a_login_key_alone_cannot_change_the_signing_key(
    world: World, tmp_path: Path
) -> None:
    buyer, _ = helpers.buyer_and_seller(world, tmp_path)
    file = buyer.home.folder / "signing-key.json"
    file.unlink()
    buyer.home.first_signing_key()  # A thief's own key.
    with pytest.raises(ExchangeError) as refused:
        joining.replace_key(buyer.home, buyer.http)
    assert refused.value.problem == "wrong-signature"


def test_a_lost_key_never_reuses_an_unfinished_one(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exchange may already know that key, or a thief may have copied it."""
    buyer, _ = helpers.buyer_and_seller(world, tmp_path)

    def crash(_: AgentFolder) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(AgentFolder, "use_next_signing_key", crash)
        with pytest.raises(KeyboardInterrupt):
            joining.replace_key(buyer.home, buyer.http)
    unfinished = buyer.home.next_signing_key().public.id
    with pytest.raises(ConnectorError, match="in time"):
        joining.replace_lost_key(
            buyer.home, buyer.http, say=print, wait_seconds=0.1
        )
    server_helpers.ok(buyer.owner.confirm(Revoke(agent=buyer.id, item="key")))
    new = joining.replace_lost_key(
        buyer.home,
        buyer.http,
        say=lambda text: (
            server_helpers.ok(buyer.owner.confirm(helpers.change_in(text)))
            and None
        ),
        wait_seconds=10,
    )
    assert new != unfinished
    assert {new, unfinished} < buyer.home.my_keys()


def test_joining_again_without_the_key_does_not_say_done(
    world: World, tmp_path: Path
) -> None:
    machine = helpers.join(world, tmp_path, "atlas")
    (machine.home.folder / "signing-key.json").unlink()
    with pytest.raises(ConnectorError, match="--lost"):
        joining.join(
            machine.home,
            machine.http,
            str(world.http.base_url),
            Label("atlas"),
            listed=False,
            say=print,
        )


def test_a_key_lost_while_joining_can_be_replaced(
    world: World, tmp_path: Path
) -> None:
    machine = helpers.join(world, tmp_path, "atlas")
    known = machine.home.known()
    assert known is not None
    machine.home.remember(known.model_copy(update={"agent": None}))
    (machine.home.folder / "signing-key.json").unlink()
    with pytest.raises(ConnectorError, match="--lost"):
        joining.join(
            machine.home,
            machine.http,
            str(world.http.base_url),
            Label("atlas"),
            listed=False,
            say=print,
        )
    with pytest.raises(ConnectorError, match="Nobody confirmed"):
        joining.replace_lost_key(
            machine.home, machine.http, say=print, wait_seconds=0.1
        )


def test_joining_survives_a_short_failure(world: World, tmp_path: Path) -> None:
    owner = world.principal("atlas-owner")
    machine = Machine(AgentFolder(tmp_path / "atlas"), owner, "atlas")
    failed: list[str] = []

    def confirm(text: str) -> None:
        server_helpers.ok(owner.confirm(helpers.change_in(text)))

        def fail_once(
            request: httpx2.Request, answer: httpx2.Response
        ) -> httpx2.Response:
            if failed:
                return answer
            failed.append(request.url.path)
            raise httpx2.ConnectError("no network")

        machine.wire.change = fail_once

    me = joining.join(
        machine.home,
        machine.http,
        str(world.http.base_url),
        Label("atlas"),
        listed=False,
        say=confirm,
        wait_seconds=10,
    )
    assert failed
    assert me.principal == owner.id


def test_two_commands_at_once_do_not_replace_each_others_keys(
    tmp_path: Path,
) -> None:
    home = AgentFolder(tmp_path / "atlas")
    first = home.first_signing_key().public
    with pytest.raises(ConnectorError, match="Another command"):
        home._new_signing_key("signing-key.json")  # pyright: ignore[reportPrivateUsage]
    assert home.signing_key().public == first
    assert not list(home.folder.glob(".new-*"))


@pytest.mark.parametrize("name", ["token_endpoint", "registration_endpoint"])
def test_keys_and_logins_never_travel_without_encryption(
    world: World, tmp_path: Path, name: str
) -> None:
    machine = Machine(
        AgentFolder(tmp_path / "atlas"), world.principal("o"), "atlas"
    )

    def change(
        request: httpx2.Request, answer: httpx2.Response
    ) -> httpx2.Response:
        if "well-known" not in request.url.path:
            return answer
        return httpx2.Response(
            200, json=answer.json() | {name: "http://login.example/x"}
        )

    machine.wire.change = change
    with pytest.raises(ConnectorError, match="must start with https"):
        joining.join(
            machine.home,
            machine.http,
            str(world.http.base_url),
            Label("a"),
            listed=False,
            say=print,
        )


def test_the_exchange_cannot_add_another_key(
    world: World, tmp_path: Path
) -> None:
    machine = Machine(
        AgentFolder(tmp_path / "atlas"), world.principal("o"), "atlas"
    )
    other = PrivateKey.generate().public.id
    machine.wire.change = lambda request, answer: (
        httpx2.Response(200, json=answer.json() | {"key": other})
        if request.url.path == "/joins"
        else answer
    )
    with pytest.raises(ConnectorError, match="another key"):
        joining.join(
            machine.home,
            machine.http,
            str(world.http.base_url),
            Label("a"),
            listed=False,
            say=print,
            wait_seconds=0.1,
        )
