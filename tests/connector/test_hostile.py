"""An exchange that lies, and a network that fails.

The agent's key must not be fooled.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.connector import helpers
from tests.connector.helpers import ORDER, Machine
from tests.server.helpers import World
from transactor.connector import client
from transactor.connector.agent import Agent
from transactor.connector.errors import (
    ConnectorError,
    DishonestError,
    UnreachableError,
)
from transactor.connector.views.deals import DealView
from transactor.protocol import statements
from transactor.protocol.api import (
    MandateInfo,
    ReceiptInfo,
    RequestId,
    TransactionInfo,
)
from transactor.protocol.base import Struct
from transactor.protocol.canonical import Digest, Salt
from transactor.protocol.envelope import Suggestion
from transactor.protocol.ids import (
    ExchangeId,
    PrincipalId,
    RoleName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import PrivateKey
from transactor.protocol.receipts import Receipt, RecordedSignature

RECEIPT = "transactor-receipt+jws"

type Lie = Callable[[TransactionInfo], TransactionInfo]


@pytest.fixture(autouse=True)
def _no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "_PAUSES", (0, 0, 0))


def draft(agent: Agent, seller: Machine, request: str = "r1") -> DealView:
    return agent.create(
        RequestId(request),
        TemplateName("purchase-order"),
        ORDER,
        {RoleName("seller"): seller.id},
    )


def changed[T: Struct](info: T, **changes: Any) -> T:
    return info.model_copy(update=changes)


def lie_about(
    machine: Machine, kind: type[Any], lie: Callable[[Any], Struct], end: str
) -> None:
    """From now on, answers are changed.

    This is for requests whose path ends like this.
    """

    def change(
        request: httpx2.Request, answer: httpx2.Response
    ) -> httpx2.Response:
        if not request.url.path.endswith(end) or not answer.is_success:
            return answer
        told = lie(kind.model_validate_json(answer.content))
        return httpx2.Response(200, content=told.model_dump_json())

    machine.wire.change = change


def other_terms(info: TransactionInfo) -> TransactionInfo:
    terms = info.content.terms | {"quantity": "5000"}
    return changed(info, content=changed(info.content, terms=terms))


def other_preview(info: TransactionInfo) -> TransactionInfo:
    return changed(info, content=changed(info.content, preview={}))


def other_exchange(info: TransactionInfo) -> TransactionInfo:
    fake = ExchangeId("exc_" + "0" * 26)
    return changed(info, envelope=changed(info.envelope, exchange=fake))


def other_owner(info: TransactionInfo) -> TransactionInfo:
    fake = PrincipalId("prn_" + "0" * 26)
    parties = tuple(
        changed(party, principal=fake) for party in info.envelope.parties
    )
    return changed(info, envelope=changed(info.envelope, parties=parties))


def other_deal(info: TransactionInfo) -> TransactionInfo:
    return changed(info, id=TransactionId("txn_" + "0" * 26))


LIES: list[Lie] = [
    other_terms,
    other_preview,
    other_exchange,
    other_owner,
    other_deal,
]


@pytest.mark.parametrize("lie", LIES)
def test_a_deal_that_does_not_fit_is_neither_shown_nor_signed(
    world: World, tmp_path: Path, lie: Lie
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    deal = draft(atlas, seller)
    lie_about(buyer, TransactionInfo, lie, deal.transaction)
    with pytest.raises(DishonestError):
        atlas.look(deal.transaction)
    # Even if the model names exactly the hash that the lie would have.
    for seen in (deal.hash, lie(buyer_info(buyer, deal)).envelope.hash()):
        with pytest.raises(DishonestError):
            atlas.propose(deal.transaction, seen)
    assert buyer.wire.signatures() == 0


def buyer_info(machine: Machine, deal: DealView) -> TransactionInfo:
    for request, content in zip(
        machine.wire.sent, machine.wire.answered, strict=True
    ):
        if request.method == "POST" and request.url.path == "/transactions":
            return TransactionInfo.model_validate_json(content)
    raise AssertionError(deal.transaction)


def test_a_deal_swapped_after_the_preview_is_not_signed(
    world: World, tmp_path: Path
) -> None:
    """The new deal fits together perfectly.

    It is just not what the model has read.
    """
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    deal = draft(atlas, seller)

    def swap(info: TransactionInfo) -> TransactionInfo:
        content = other_terms(info).content
        return changed(
            info,
            content=content,
            envelope=changed(info.envelope, content=content.hash()),
        )

    lie_about(buyer, TransactionInfo, swap, deal.transaction)
    with pytest.raises(ConnectorError, match="Nothing was signed"):
        atlas.propose(deal.transaction, deal.hash)
    assert buyer.wire.signatures() == 0


def hide_steps(preview: dict[str, Any]) -> dict[str, Any]:
    return preview | {"moves": {"hidden": preview["moves"]}}


def hide_calls(preview: dict[str, Any]) -> dict[str, Any]:
    return preview | {"calls": ["pays 5000 EUR"]}


def unknown_part(preview: dict[str, Any]) -> dict[str, Any]:
    return preview | {"later": "pays 5000 EUR"}


def unclear_commitment(preview: dict[str, Any]) -> dict[str, Any]:
    return preview | {"commitments": [{"agent": "x"}]}


@pytest.mark.parametrize(
    "hide", [hide_steps, hide_calls, unknown_part, unclear_commitment]
)
def test_a_preview_that_we_cannot_read_is_refused(
    world: World,
    tmp_path: Path,
    hide: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    """Otherwise the model would sign parts that it was never shown."""
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    deal = draft(atlas, seller)

    def lie(info: TransactionInfo) -> TransactionInfo:
        content = changed(info.content, preview=hide(info.content.preview))
        return changed(
            info,
            content=content,
            envelope=changed(info.envelope, content=content.hash()),
        )

    lie_about(buyer, TransactionInfo, lie, deal.transaction)
    with pytest.raises(DishonestError, match="does not understand"):
        atlas.look(deal.transaction)


def test_the_model_sees_the_whole_terms(world: World, tmp_path: Path) -> None:
    """It also hears about every effect.

    tests/connector/test_preview.py checks that.
    """
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    deal = draft(buyer.open(), seller)
    assert (
        deal.written_by_parties.terms == buyer_info(buyer, deal).content.terms
    )


def test_only_a_deal_that_was_shown_is_signed(
    world: World, tmp_path: Path
) -> None:
    """Text in one deal could tell the model to accept another one.

    The text would name the hash of that one.
    """
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas, nova = buyer.open(), seller.open()
    deal = draft(atlas, seller)
    atlas.propose(deal.transaction, deal.hash)
    with pytest.raises(ConnectorError, match="preview_transaction first"):
        nova.accept(deal.transaction, deal.hash)
    assert seller.wire.signatures() == 0
    nova.look(deal.transaction)
    assert nova.accept(deal.transaction, deal.hash).state == "accepted"
    # After a restart, repeating what was already done needs no new look.
    assert seller.open().accept(deal.transaction, deal.hash).state == "accepted"


def forge(signature: RecordedSignature, thief: PrivateKey) -> RecordedSignature:
    said = statements.check(signature.token, signature.key).statement
    signed = statements.sign(
        thief, said.envelope, said.action, mandate=said.mandate
    )
    return changed(signature, key=thief.public, token=signed.token)


def test_our_own_signature_cannot_be_invented(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas, thief = buyer.open(), PrivateKey.generate()
    deal = withdrawn(buyer, seller)

    def invent(info: TransactionInfo) -> TransactionInfo:
        return changed(
            info,
            signatures=tuple(forge(each, thief) for each in info.signatures),
        )

    def invent_receipt(info: ReceiptInfo) -> ReceiptInfo:
        receipt = info.key.open(info.token, Receipt, RECEIPT)
        signatures = tuple(forge(each, thief) for each in receipt.signatures)
        lie = changed(receipt, signatures=signatures)
        return changed(info, token=world.exchange.key.sign(lie, RECEIPT))

    lie_about(buyer, ReceiptInfo, invent_receipt, "/receipt")
    with pytest.raises(DishonestError, match="not yours"):
        atlas.receipt(deal.transaction)
    assert not buyer.home.receipt_file(deal.transaction).exists()

    lie_about(buyer, TransactionInfo, invent, deal.transaction)
    with pytest.raises(DishonestError, match="not yours"):
        atlas.look(deal.transaction)


def test_signatures_that_do_not_belong_are_not_shown(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    first, second = draft(atlas, seller, "r1"), draft(atlas, seller, "r2")
    signed: list[TransactionInfo] = []
    lie_about(
        buyer,
        TransactionInfo,
        lambda info: signed.append(info) or info,
        first.transaction,
    )
    atlas.propose(first.transaction, first.hash)
    atlas.look(first.transaction)
    [genuine] = signed[-1].signatures

    lies = {
        "another deal": (second, genuine),
        "not genuine": (
            first,
            changed(genuine, key=PrivateKey.generate().public),
        ),
    }
    for words, (deal, signature) in lies.items():

        def borrow(
            info: TransactionInfo, signature: RecordedSignature = signature
        ) -> TransactionInfo:
            return changed(info, signatures=(signature,))

        lie_about(buyer, TransactionInfo, borrow, deal.transaction)
        with pytest.raises(DishonestError, match=words):
            atlas.look(deal.transaction)


def test_a_changed_suggestion_is_not_shown(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas, nova = buyer.open(), seller.open()
    deal = draft(atlas, seller)
    atlas.propose(deal.transaction, deal.hash)
    nova.look(deal.transaction)
    nova.reject(deal.transaction, deal.hash, ORDER)

    def other(info: TransactionInfo) -> TransactionInfo:
        assert info.suggestion is not None
        return changed(
            info,
            suggestion=changed(
                info.suggestion, terms=ORDER | {"quantity": "9"}
            ),
        )

    lies: list[Lie] = [other, lambda info: changed(info, suggestion=None)]
    for lie in lies:
        lie_about(buyer, TransactionInfo, lie, deal.transaction)
        with pytest.raises(DishonestError, match="suggested terms"):
            atlas.look(deal.transaction)


def test_suggested_terms_that_nobody_signed_are_not_shown(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    deal = draft(atlas, seller)
    invented = Suggestion(terms=ORDER | {"quantity": "9"}, salt=Salt.random())
    lie_about(
        buyer,
        TransactionInfo,
        lambda info: changed(info, suggestion=invented),
        deal.transaction,
    )
    with pytest.raises(DishonestError, match="nobody signed"):
        atlas.look(deal.transaction)


def test_a_commit_is_not_signed_before_everyone_agreed(
    world: World, tmp_path: Path
) -> None:
    """The exchange could keep the signature, and use it later.

    That is once the others have accepted.
    """
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    deal = draft(atlas, seller)
    atlas.propose(deal.transaction, deal.hash)
    with pytest.raises(ConnectorError, match="Not everyone has agreed"):
        atlas.commit(deal.transaction, deal.hash, 0)
    assert buyer.wire.signatures() == 1


def test_a_missing_receipt_does_not_hide_that_it_worked(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    deal = draft(atlas, seller)
    atlas.propose(deal.transaction, deal.hash)
    missing = {"problem": "not-found", "title": "Nothing here", "status": 404}
    buyer.wire.change = lambda request, answer: (
        httpx2.Response(404, json=missing)
        if request.url.path.endswith("/receipt")
        else answer
    )
    assert atlas.back_out(deal.transaction, deal.hash).state == "cancelled"
    assert atlas.collect_receipts() == 0
    buyer.wire.change = lambda _, answer: answer
    # A damaged file of another deal does not stop the rest.
    (buyer.home.folder / "deals" / ("txn_" + "0" * 32 + ".json")).write_text(
        "{"
    )
    assert atlas.collect_receipts() == 1


def test_an_outsider_does_not_sign(world: World, tmp_path: Path) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    other = helpers.join(world, tmp_path, "other")
    deal = draft(buyer.open(), seller)
    info = buyer_info(buyer, deal)
    outsider = other.open()
    other.wire.change = lambda request, answer: (
        httpx2.Response(200, content=info.model_dump_json())
        if request.url.path.endswith(info.id)
        else answer
    )
    with pytest.raises(ConnectorError, match="not a party"):
        outsider.accept(deal.transaction, deal.hash)
    assert other.wire.signatures() == 0


def test_a_wrong_mandate_is_not_signed(world: World, tmp_path: Path) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    deal = draft(atlas, seller)
    theirs = seller.open()
    real = theirs._client.mandate()  # pyright: ignore[reportPrivateUsage]

    def no_limits(info: MandateInfo) -> MandateInfo:
        return changed(info, mandate=info.mandate | {"limits": []})

    lies: list[Callable[[MandateInfo], MandateInfo]] = [
        no_limits,
        lambda _: real,
    ]
    for lie in lies:
        lie_about(buyer, MandateInfo, lie, "/me/mandate")
        with pytest.raises(DishonestError):
            atlas.propose(deal.transaction, deal.hash)
    assert buyer.wire.signatures() == 0


def withdrawn(buyer: Machine, seller: Machine, request: str = "r1") -> DealView:
    """Ended, but with the receipt held back."""
    atlas = buyer.open()
    deal = draft(atlas, seller, request)
    atlas.propose(deal.transaction, deal.hash)
    hold = buyer.wire.change
    buyer.wire.change = lambda request, answer: (
        httpx2.Response(503)
        if request.url.path.endswith("/receipt")
        else answer
    )
    assert atlas.back_out(deal.transaction, deal.hash).state == "cancelled"
    buyer.wire.change = hold
    assert not buyer.home.receipt_file(deal.transaction).exists()
    return deal


def test_a_false_receipt_is_never_saved(world: World, tmp_path: Path) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    deal, other = withdrawn(buyer, seller), withdrawn(buyer, seller, "r2")
    atlas = buyer.open()
    genuine: list[ReceiptInfo] = []
    lie_about(
        buyer,
        ReceiptInfo,
        lambda info: genuine.append(info) or info,
        "/receipt",
    )
    atlas.receipt(other.transaction)
    thief = PrivateKey.generate()

    def other_content(info: ReceiptInfo) -> ReceiptInfo:
        return changed(info, content=changed(info.content, terms={}))

    lies: list[Callable[[ReceiptInfo], ReceiptInfo]] = [
        lambda _: genuine[0],
        lambda info: changed(info, key=thief.public),
        # Perfect, except that another key signed it.
        lambda info: changed(
            info,
            key=thief.public,
            token=thief.sign(
                info.key.open(info.token, Receipt, RECEIPT), RECEIPT
            ),
        ),
        other_content,
    ]
    for lie in lies:
        lie_about(buyer, ReceiptInfo, lie, "/receipt")
        with pytest.raises(DishonestError):
            atlas.receipt(deal.transaction)
        assert atlas.collect_receipts() == 0
        assert not buyer.home.receipt_file(deal.transaction).exists()
    buyer.wire.change = lambda _, answer: answer
    assert atlas.collect_receipts() == 1


def test_a_receipt_must_be_about_the_deal_that_was_signed(
    world: World, tmp_path: Path
) -> None:
    """The exchange could invent keys and sign a receipt with other terms."""
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    deal = withdrawn(buyer, seller)
    kept = buyer.home.kept_deal(deal.transaction)
    assert kept is not None
    other = Digest("0" * len(kept.envelope.content))
    buyer.home.keep_deal(
        changed(kept, envelope=changed(kept.envelope, content=other))
    )
    with pytest.raises(DishonestError, match="another deal"):
        buyer.open().receipt(deal.transaction)


def test_a_saved_receipt_needs_no_exchange_and_stays(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    deal = withdrawn(buyer, seller)
    atlas = buyer.open()
    first = atlas.receipt(deal.transaction)
    sent = len(buyer.wire.sent)
    assert atlas.receipt(deal.transaction) == first
    assert len(buyer.wire.sent) == sent


def test_lost_answers_change_nothing_twice(
    world: World, tmp_path: Path
) -> None:
    """Every request arrives, but its first answer is lost."""
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas, nova = buyer.open(), seller.open()
    for machine in (buyer, seller):
        lost: set[tuple[str, str, bytes]] = set()

        def lose(
            request: httpx2.Request,
            answer: httpx2.Response,
            lost: set[tuple[str, str, bytes]] = lost,
        ) -> httpx2.Response:
            this = (request.method, request.url.path, request.content)
            if "/login" in request.url.path or this in lost:
                return answer
            lost.add(this)
            raise httpx2.ReadError("the cable was pulled")

        machine.wire.change = lose
    deal = draft(atlas, seller)
    assert atlas.propose(deal.transaction, deal.hash).state == "proposed"
    nova.look(deal.transaction)
    assert nova.accept(deal.transaction, deal.hash).state == "accepted"
    assert nova.back_out(deal.transaction, deal.hash).state == "cancelled"
    assert len(atlas.deals("mine", [], 0)[0]) == 1


def test_without_a_network_the_model_hears_that_it_can_repeat(
    world: World, tmp_path: Path
) -> None:
    buyer, seller = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    deal = draft(atlas, seller)

    def cut(_: httpx2.Request) -> None:
        raise httpx2.ConnectError("no route")

    buyer.wire.before = cut
    with pytest.raises(UnreachableError, match="safe to try again"):
        atlas.propose(deal.transaction, deal.hash)
    buyer.wire.before = lambda _: None
    assert atlas.propose(deal.transaction, deal.hash).state == "proposed"


def test_a_refused_token_is_renewed_once(world: World, tmp_path: Path) -> None:
    buyer, _ = helpers.buyer_and_seller(world, tmp_path)
    atlas = buyer.open()
    atlas.balances()
    given, refused = world.login_provider.tokens_given, 0

    def refuse(
        request: httpx2.Request, answer: httpx2.Response
    ) -> httpx2.Response:
        nonlocal refused
        if request.url.path == "/balances" and refused < 1:
            refused += 1
            return httpx2.Response(
                401,
                json={"problem": "not-logged-in", "title": "x", "status": 401},
            )
        return answer

    buyer.wire.change = refuse
    atlas.balances()
    assert world.login_provider.tokens_given == given + 1
    # If it keeps refusing, we stop instead of asking for tokens forever.
    refused = -100
    with pytest.raises(ConnectorError):
        atlas.balances()
    assert world.login_provider.tokens_given <= given + 2
