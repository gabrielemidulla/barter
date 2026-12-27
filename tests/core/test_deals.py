"""The scenarios from the spec, one test each."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta

import pytest

from tests import helpers
from tests.helpers import (
    BUDGET,
    BUYER,
    CREDITS,
    EUR,
    NOW,
    OPERATOR_ID,
    SALT,
    SELLER,
    SENSOR,
    SOLD,
    Agent,
    CloseListing,
    Exchange,
    Listing,
    ListingTerms,
    PaidWork,
    PurchaseOrder,
    Refund,
    UnlockTerms,
    UnlockWork,
    WorkTerms,
)
from transactor.core import calls as fx
from transactor.core import transitions
from transactor.core.decisions import Problem, Refused, WaitsForApproval
from transactor.core.ledger import AccountId, AssetId
from transactor.core.mandates import Limit
from transactor.core.states import (
    Accepted,
    Cancelled,
    Committed,
    Committing,
    Draft,
    Proposed,
    RolledBack,
)
from transactor.core.template import (
    OPERATOR,
    Account,
    Asset,
    Move,
    Request,
    TemplateError,
)
from transactor.protocol import receipts, statements
from transactor.protocol.amounts import Amount
from transactor.protocol.canonical import Digest
from transactor.protocol.envelope import Link, LinkKind, Suggestion
from transactor.protocol.ids import TransactionId
from transactor.protocol.receipts import Outcome
from transactor.protocol.statements import StatementKind
from transactor.simulation.template_check import memory_exchange

PAID, SHIPPED = fx.Done("pay_1"), fx.Done("ship_1")


def bought(exchange: Exchange, atlas: Agent, nova: Agent) -> TransactionId:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    memory_exchange.ok(exchange.commit(deal, atlas))
    assert isinstance(exchange.run_worker(deal, PAID, SHIPPED), Committed)
    return deal


def sold(exchange: Exchange, nova: Agent) -> Amount:
    account = AccountId(owner=nova.principal, name=SOLD)
    return exchange.ledger.balance(
        account, AssetId.of(nova.principal, SENSOR)
    ).total


def test_a_purchase_order(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    assert isinstance(
        memory_exchange.ok(exchange.propose(deal, atlas)), Proposed
    )
    assert isinstance(memory_exchange.ok(exchange.accept(deal, nova)), Accepted)
    assert exchange.available(nova.principal, nova.principal, SENSOR) == Amount(
        100
    )

    assert isinstance(
        memory_exchange.ok(exchange.commit(deal, atlas)), Committing
    )
    assert exchange.available(nova.principal, nova.principal, SENSOR) == Amount(
        50
    )
    assert exchange.available(
        atlas.principal, atlas.principal, BUDGET
    ) == Amount(3650)

    assert isinstance(exchange.run_worker(deal, PAID, SHIPPED), Committed)
    assert sold(exchange, nova) == Amount(50)

    state = exchange.deals[deal]
    receipt = receipts.verify(
        exchange.receipts[deal].token, exchange.key.public, state.deal.content
    )
    assert receipt.outcome is Outcome.COMMITTED
    assert [s.agent for s in receipt.signatures] == [
        atlas.id,
        nova.id,
        atlas.id,
    ]


def test_a_failed_charge_releases_everything(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    memory_exchange.ok(exchange.commit(deal, atlas))
    assert isinstance(exchange.run_worker(deal, fx.Failed()), RolledBack)
    assert exchange.available(nova.principal, nova.principal, SENSOR) == Amount(
        100
    )
    assert exchange.available(
        atlas.principal, atlas.principal, BUDGET
    ) == Amount(5000)


def test_the_seller_asks_for_more(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    first = exchange.draft(
        PurchaseOrder(), helpers.order(price="25"), atlas, nova
    )
    memory_exchange.ok(exchange.propose(first, atlas))
    memory_exchange.ok(exchange.reject(first, nova))
    link = (LinkKind.REPLACES, first)
    second = exchange.draft(
        PurchaseOrder(), helpers.order(price="27"), atlas, nova, link=link
    )
    exchange.agree(second, atlas, nova)
    assert isinstance(
        memory_exchange.ok(exchange.commit(second, atlas)), Committing
    )


def test_a_replacement_cancels_an_open_offer(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    first = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    memory_exchange.ok(exchange.propose(first, atlas))
    link = (LinkKind.REPLACES, first)
    second = exchange.draft(
        PurchaseOrder(), helpers.order("10"), atlas, nova, link=link
    )
    third = exchange.draft(
        PurchaseOrder(), helpers.order("20"), atlas, nova, link=link
    )
    assert isinstance(exchange.deals[first], Proposed)
    memory_exchange.ok(exchange.propose(second, atlas))
    assert isinstance(exchange.deals[first], Cancelled)
    assert exchange.propose(third, atlas) == Refused(Problem.LINK)


def test_a_committing_deal_cannot_be_replaced(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    first = exchange.draft(PurchaseOrder(), helpers.order("10"), atlas, nova)
    exchange.agree(first, atlas, nova)
    link = (LinkKind.REPLACES, first)
    second = exchange.draft(
        PurchaseOrder(), helpers.order("20"), atlas, nova, link=link
    )
    memory_exchange.ok(exchange.commit(first, atlas))
    assert exchange.propose(second, atlas) == Refused(Problem.LINK)


def test_only_the_newest_offer_can_be_replaced(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    offers = [exchange.draft(PurchaseOrder(), helpers.order("5"), atlas, nova)]
    memory_exchange.ok(exchange.propose(offers[0], atlas))
    for _ in range(2):
        link = (LinkKind.REPLACES, offers[-1])
        offers.append(
            exchange.draft(
                PurchaseOrder(), helpers.order("5"), atlas, nova, link=link
            )
        )
        memory_exchange.ok(exchange.propose(offers[-1], atlas))
    link = (LinkKind.REPLACES, offers[0])
    again = exchange.draft(
        PurchaseOrder(), helpers.order("5"), atlas, nova, link=link
    )
    assert exchange.propose(again, atlas) == Refused(Problem.LINK)


def test_a_replaced_offer_does_not_use_up_the_limit(
    exchange: Exchange, nova: Agent
) -> None:
    buyer = exchange.join(helpers.make_agent("small", per_period="1500"))
    first = exchange.draft(PurchaseOrder(), helpers.order(), buyer, nova)
    memory_exchange.ok(exchange.propose(first, buyer))
    link = (LinkKind.REPLACES, first)
    second = exchange.draft(
        PurchaseOrder(), helpers.order("40"), buyer, nova, link=link
    )
    exchange.agree(second, buyer, nova)


def test_suggested_terms_must_match_what_was_signed(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    memory_exchange.ok(exchange.propose(deal, atlas))
    state = exchange.deals[deal]
    assert isinstance(state, Proposed)
    mine = Suggestion(terms={"price": "30"}, salt=SALT)
    other = Suggestion(terms={"price": "3"}, salt=SALT)
    envelope = state.deal.envelope.hash()
    signed = statements.sign(
        nova.key, envelope, StatementKind.REJECT, suggestion=mine.hash()
    )
    facts = exchange.facts(state.deal)
    for wrong in (None, other):
        result = transitions.reject(state, nova.id, signed, facts, wrong)
        assert result == Refused(Problem.WRONG_SIGNATURE)
    assert isinstance(
        memory_exchange.ok(exchange.reject(deal, nova, mine)), Cancelled
    )


def test_either_side_can_walk_away_after_accepting(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    assert isinstance(
        memory_exchange.ok(exchange.withdraw(deal, nova)), Cancelled
    )
    token = exchange.receipts[deal].token
    assert (
        receipts.verify(token, exchange.key.public).outcome is Outcome.CANCELLED
    )


def test_a_late_commit_cancels(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    exchange.now += timedelta(hours=24)
    state = memory_exchange.ok(exchange.commit(deal, atlas))
    assert isinstance(state, Cancelled)
    assert state.reason == Problem.EXPIRED
    receipts.verify(exchange.receipts[deal].token, exchange.key.public)


def test_only_the_initiator_commits(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    assert exchange.commit(deal, nova) == Refused(Problem.NOT_YOUR_TURN)


def test_a_stranger_cannot_sign(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    mallory = exchange.join(helpers.make_agent("mallory"))
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    memory_exchange.ok(exchange.propose(deal, atlas))
    assert exchange.accept(deal, mallory) == Refused(Problem.NOT_A_PARTY)
    assert exchange.withdraw(deal, mallory) == Refused(Problem.NOT_A_PARTY)


def test_a_signature_for_another_deal_is_refused(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    memory_exchange.ok(exchange.propose(deal, atlas))
    state = exchange.deals[deal]
    assert isinstance(state, Proposed)
    assert nova.mandate is not None
    signed = statements.sign(
        nova.key,
        Digest("0" * 64),
        StatementKind.ACCEPT,
        mandate=nova.mandate.hash(),
    )
    result = transitions.accept(
        state, nova.id, signed, exchange.facts(state.deal)
    )
    assert result == Refused(Problem.WRONG_SIGNATURE)


def test_two_buyers_want_the_last_stock(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    rival = exchange.join(helpers.make_agent("rival"))
    exchange.give(rival.principal, rival.principal, BUDGET, "5000")
    first = exchange.draft(
        PurchaseOrder(), helpers.order("60", "10"), atlas, nova
    )
    second = exchange.draft(
        PurchaseOrder(), helpers.order("60", "10"), rival, nova
    )
    exchange.agree(first, atlas, nova)
    exchange.agree(second, rival, nova)
    assert isinstance(
        memory_exchange.ok(exchange.commit(first, atlas)), Committing
    )
    state = memory_exchange.ok(exchange.commit(second, rival))
    assert isinstance(state, Cancelled)
    assert state.reason == Problem.CONDITION


def test_too_little_budget_is_found_at_commit(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    del atlas
    poor = exchange.join(helpers.make_agent("poor"))
    deal = exchange.draft(PurchaseOrder(), helpers.order(), poor, nova)
    exchange.agree(deal, poor, nova)
    state = memory_exchange.ok(exchange.commit(deal, poor))
    assert isinstance(state, Cancelled)
    assert state.reason == Problem.CONDITION


# Mandates


def test_open_offers_count_toward_the_limit(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    for _ in range(2):
        memory_exchange.ok(
            exchange.propose(
                exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova),
                atlas,
            )
        )
    third = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    assert exchange.propose(third, atlas) == Refused(Problem.MANDATE)
    memory_exchange.ok(exchange.withdraw(TransactionId("txn_1"), atlas))
    memory_exchange.ok(exchange.propose(third, atlas))


def test_received_offers_do_not_use_up_a_limit(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    for _ in range(2):
        memory_exchange.ok(
            exchange.propose(
                exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova),
                atlas,
            )
        )
    exchange.give(nova.principal, nova.principal, BUDGET, "5000")
    exchange.give(atlas.principal, atlas.principal, SENSOR, "100")
    memory_exchange.ok(
        exchange.propose(
            exchange.draft(PurchaseOrder(), helpers.order(), nova, atlas), nova
        )
    )


def test_a_new_period_starts_a_new_limit(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    for _ in range(2):
        memory_exchange.ok(
            exchange.propose(
                exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova),
                atlas,
            )
        )
    exchange.now += timedelta(days=7)
    memory_exchange.ok(
        exchange.propose(
            exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova), atlas
        )
    )


def test_a_smaller_mandate_applies_at_commit(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    assert nova.mandate is not None
    small = Limit(asset=EUR, per_deal=Amount(100), per_period=Amount(100))
    nova.mandate = nova.mandate.model_copy(update={"limits": (small,)})
    state = memory_exchange.ok(exchange.commit(deal, atlas))
    assert isinstance(state, Cancelled)
    assert state.reason == Problem.MANDATE


@pytest.mark.parametrize(
    "change",
    [
        {"templates": ()},
        {"counterparties": ()},
        {"limits": ()},
        {"expires_at": NOW},
    ],
)
def test_what_a_mandate_does_not_name_is_refused(
    exchange: Exchange, atlas: Agent, nova: Agent, change: dict[str, object]
) -> None:
    assert atlas.mandate is not None
    atlas.mandate = atlas.mandate.model_copy(update=change)
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    assert exchange.propose(deal, atlas) == Refused(Problem.MANDATE)


def test_a_person_must_approve_a_large_deal(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    assert atlas.mandate is not None
    limit = atlas.mandate.limits[0].model_copy(
        update={"approval_above": Amount(1000)}
    )
    atlas.mandate = atlas.mandate.model_copy(update={"limits": (limit,)})
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    assert exchange.propose(deal, atlas) == WaitsForApproval()

    exchange.approvals.add(
        (atlas.id, exchange.deals[deal].deal.envelope.hash())
    )
    exchange.agree(deal, atlas, nova)
    memory_exchange.ok(exchange.commit(deal, atlas))
    exchange.run_worker(deal, PAID, SHIPPED)
    receipt = receipts.verify(
        exchange.receipts[deal].token, exchange.key.public
    )
    assert [s.approved_by_principal for s in receipt.signatures] == [
        True,
        False,
        False,
    ]


def test_revoking(exchange: Exchange, atlas: Agent, nova: Agent) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    memory_exchange.ok(exchange.propose(deal, atlas))
    nova.revoked = True
    assert exchange.accept(deal, nova) == Refused(Problem.WRONG_SIGNATURE)

    nova.revoked, nova.mandate = False, None
    assert exchange.accept(deal, nova) == Refused(Problem.MANDATE)
    assert isinstance(
        memory_exchange.ok(exchange.reject(deal, nova)), Cancelled
    )


def test_a_key_revoked_after_accepting(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    nova.revoked = True
    state = memory_exchange.ok(exchange.commit(deal, atlas))
    assert isinstance(state, Cancelled)
    assert state.reason == Problem.KEY_REVOKED


def test_someone_who_only_receives_is_a_counterparty_too(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    class Gift(UnlockWork):
        def actions(self, request: Request[UnlockTerms]) -> Sequence[Move]:
            credits_ = Asset(OPERATOR, CREDITS)
            return [
                Move(
                    credits_,
                    request.terms.credits,
                    Account(BUYER),
                    Account(SELLER),
                )
            ]

    link = (LinkKind.FOLLOWS, work(exchange, atlas, nova))
    terms = UnlockTerms(credits=Amount(10), to=SELLER)
    gift = exchange.draft(Gift(), terms, atlas, link=link)
    release = exchange.draft(UnlockWork(), terms, atlas, link=link)
    assert atlas.mandate is not None
    atlas.mandate = atlas.mandate.model_copy(update={"counterparties": ()})
    assert exchange.propose(gift, atlas) == Refused(Problem.MANDATE)
    # Releasing escrow is fine: who receives it was agreed earlier.
    memory_exchange.ok(exchange.propose(release, atlas))


def test_a_disabled_template(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.disabled.add(PurchaseOrder.name)
    assert exchange.propose(deal, atlas) == Refused(Problem.TEMPLATE_DISABLED)


# Refunds


def test_refunds_are_limited_for_each_thing(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = bought(exchange, atlas, nova)
    link = (LinkKind.REVERSES, deal)

    money = exchange.draft(
        Refund(), helpers.giving_back("0", "1350"), nova, atlas, link=link
    )
    again = exchange.draft(
        Refund(), helpers.giving_back("0", "1"), nova, atlas, link=link
    )
    goods = exchange.draft(
        Refund(), helpers.giving_back("50", "0"), nova, atlas, link=link
    )
    after = exchange.draft(
        Refund(), helpers.giving_back("1", "0"), nova, atlas, link=link
    )

    exchange.agree(money, nova, atlas)
    memory_exchange.ok(exchange.commit(money, nova))
    # Even while the first refund is still being paid out.
    assert exchange.propose(again, nova) == Refused(Problem.LINK)
    exchange.run_worker(money, fx.Done("ref_1"))

    exchange.agree(goods, nova, atlas)
    assert isinstance(
        memory_exchange.ok(exchange.commit(goods, nova)), Committed
    )
    assert exchange.available(nova.principal, nova.principal, SENSOR) == Amount(
        100
    )
    assert exchange.propose(after, nova) == Refused(Problem.LINK)


def test_two_agreed_refunds_cannot_both_commit(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    link = (LinkKind.REVERSES, bought(exchange, atlas, nova))
    first = exchange.draft(
        Refund(), helpers.giving_back("0", "1000"), nova, atlas, link=link
    )
    second = exchange.draft(
        Refund(), helpers.giving_back("0", "1000"), nova, atlas, link=link
    )
    exchange.agree(first, nova, atlas)
    exchange.agree(second, nova, atlas)
    memory_exchange.ok(exchange.commit(first, nova))
    state = memory_exchange.ok(exchange.commit(second, nova))
    assert isinstance(state, Cancelled)
    assert state.reason == Problem.LINK


def test_a_refund_can_come_too_late(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    link = (LinkKind.REVERSES, bought(exchange, atlas, nova))
    exchange.now += timedelta(days=30)
    late = exchange.draft(
        Refund(), helpers.giving_back("50", "1350"), nova, atlas, link=link
    )
    assert exchange.propose(late, nova) == Refused(Problem.LINK)


def test_a_stranger_cannot_read_a_deal_through_a_draft(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    mallory = exchange.join(helpers.make_agent("mallory"))
    deal = bought(exchange, atlas, nova)
    for kind in LinkKind:
        with pytest.raises(TemplateError):
            exchange.draft(
                Refund(),
                helpers.giving_back("0", "1"),
                mallory,
                atlas,
                link=(kind, deal),
            )
    with pytest.raises(TemplateError, match="no deal like this"):
        exchange.draft(
            PurchaseOrder(),
            helpers.order(),
            mallory,
            nova,
            link=(LinkKind.FOLLOWS, deal),
        )


def test_the_parties_of_a_refund_keep_their_roles(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    link = (LinkKind.REVERSES, bought(exchange, atlas, nova))
    swapped = exchange.draft(
        Refund(), helpers.giving_back("0", "1350"), atlas, nova, link=link
    )
    assert exchange.propose(swapped, atlas) == Refused(Problem.LINK)


@pytest.mark.parametrize("kind", [LinkKind.FOLLOWS, LinkKind.REPLACES])
def test_a_refund_cannot_be_disguised_as_something_else(
    exchange: Exchange, atlas: Agent, nova: Agent, kind: LinkKind
) -> None:
    deal = bought(exchange, atlas, nova)
    with pytest.raises(TemplateError, match="needs a link"):
        exchange.draft(
            Refund(),
            helpers.giving_back("0", "1350"),
            nova,
            atlas,
            link=(kind, deal),
        )
    # The core checks it again, in case a draft was made some other way.
    honest = exchange.draft(
        Refund(),
        helpers.giving_back("0", "1350"),
        nova,
        atlas,
        link=(LinkKind.REVERSES, deal),
    )
    state = exchange.deals[honest]
    envelope = state.deal.envelope.model_copy(
        update={"link": Link(kind=kind, transaction=deal)}
    )
    changed = state.deal.model_copy(update={"envelope": envelope})
    exchange.deals[honest] = Draft(changed)
    assert exchange.propose(honest, nova) == Refused(Problem.LINK)


# Escrow


def work(exchange: Exchange, atlas: Agent, nova: Agent) -> TransactionId:
    terms = WorkTerms(credits=Amount(300), deadline=NOW + timedelta(days=5))
    deal = exchange.draft(PaidWork(), terms, atlas, nova)
    exchange.agree(deal, atlas, nova)
    assert isinstance(
        memory_exchange.ok(exchange.commit(deal, atlas)), Committed
    )
    assert exchange.available(atlas.principal, OPERATOR_ID, CREDITS) == Amount(
        200
    )
    return deal


def test_escrow_cannot_open_before_the_deal_is_drafted(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    """Otherwise a buyer could take its credits back too early.

    That is, as soon as the seller relies on them.
    """
    terms = WorkTerms(credits=Amount(300), deadline=NOW)
    with pytest.raises(TemplateError, match="already passed"):
        exchange.draft(PaidWork(), terms, atlas, nova)


def test_the_buyer_alone_confirms_delivery(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    link = (LinkKind.FOLLOWS, work(exchange, atlas, nova))
    terms = UnlockTerms(credits=Amount(300), to=SELLER)
    confirm = exchange.draft(UnlockWork(), terms, atlas, link=link)
    assert isinstance(
        memory_exchange.ok(exchange.propose(confirm, atlas)), Accepted
    )
    assert isinstance(
        memory_exchange.ok(exchange.commit(confirm, atlas)), Committed
    )
    assert exchange.available(nova.principal, OPERATOR_ID, CREDITS) == Amount(
        300
    )

    twice = exchange.draft(UnlockWork(), terms, atlas, link=link)
    memory_exchange.ok(exchange.propose(twice, atlas))
    state = memory_exchange.ok(exchange.commit(twice, atlas))
    assert isinstance(state, Cancelled)
    assert state.reason == Problem.CONDITION


def test_the_buyer_reclaims_only_after_the_deadline(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    link = (LinkKind.FOLLOWS, work(exchange, atlas, nova))
    reclaim = UnlockTerms(credits=Amount(300), to=BUYER)
    early = exchange.draft(UnlockWork(), reclaim, atlas, link=link)
    assert exchange.propose(early, atlas) == Refused(Problem.LINK)
    exchange.now += timedelta(days=5)
    late = exchange.draft(UnlockWork(), reclaim, atlas, link=link)
    memory_exchange.ok(exchange.propose(late, atlas))
    assert isinstance(
        memory_exchange.ok(exchange.commit(late, atlas)), Committed
    )
    assert exchange.available(atlas.principal, OPERATOR_ID, CREDITS) == Amount(
        500
    )


def test_the_seller_cannot_release_escrow(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    link = (LinkKind.FOLLOWS, work(exchange, atlas, nova))
    terms = UnlockTerms(credits=Amount(300), to=SELLER)
    grab = exchange.draft(UnlockWork(), terms, nova, link=link)
    assert exchange.propose(grab, nova) == Refused(Problem.LINK)


def test_the_seller_cannot_release_escrow_as_itself(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    class SellerUnlocks(UnlockWork):
        initiator = SELLER

    link = (LinkKind.FOLLOWS, work(exchange, atlas, nova))
    terms = UnlockTerms(credits=Amount(300), to=SELLER)
    grab = exchange.draft(SellerUnlocks(), terms, nova, link=link)
    assert exchange.propose(grab, nova) == Refused(Problem.LINK)


def test_units_never_leave_an_account_whose_owner_did_not_sign(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    """The planner prevents this. The commit checks it again."""
    mallory = exchange.join(helpers.make_agent("mallory"))
    exchange.give(mallory.principal, mallory.principal, BUDGET, "5000")
    deal = exchange.draft(PurchaseOrder(), helpers.order(), atlas, nova)
    exchange.agree(deal, atlas, nova)
    state = exchange.deals[deal]
    assert isinstance(state, Accepted)
    hold = state.deal.plan.moves[0]
    stolen = hold.model_copy(
        update={
            "asset": AssetId.of(mallory.principal, BUDGET),
            "source": AccountId(owner=mallory.principal, name=hold.source.name),
        }
    )
    plan = state.deal.plan.model_copy(update={"moves": (stolen,)})
    exchange.deals[deal] = replace(
        state, deal=state.deal.model_copy(update={"plan": plan})
    )
    result = memory_exchange.ok(exchange.commit(deal, atlas))
    assert isinstance(result, Cancelled)
    assert result.reason == Problem.NOT_ALLOWED


# Public listings


def test_a_listing_takes_orders_until_it_is_closed(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    terms = ListingTerms(item=SENSOR)
    listing = exchange.draft(Listing(), terms, nova)
    assert isinstance(
        memory_exchange.ok(exchange.propose(listing, nova)), Accepted
    )
    memory_exchange.ok(exchange.commit(listing, nova))

    link = (LinkKind.FOLLOWS, listing)
    first = exchange.draft(
        PurchaseOrder(), helpers.order("10"), atlas, nova, link=link
    )
    exchange.agree(first, atlas, nova)
    memory_exchange.ok(exchange.commit(first, atlas))

    # There is no time limit for closing a listing.
    exchange.now += timedelta(days=200)
    close = exchange.draft(
        CloseListing(), terms, nova, link=(LinkKind.REVERSES, listing)
    )
    memory_exchange.ok(exchange.propose(close, nova))
    memory_exchange.ok(exchange.commit(close, nova))
    second = exchange.draft(
        PurchaseOrder(), helpers.order("10"), atlas, nova, link=link
    )
    assert exchange.propose(second, atlas) == Refused(Problem.LINK)


def test_a_deal_with_changed_facts_is_not_linked_to_the_wrong_original(
    exchange: Exchange, atlas: Agent, nova: Agent
) -> None:
    deal = bought(exchange, atlas, nova)
    refund = exchange.draft(
        Refund(),
        helpers.giving_back("50", "1350"),
        nova,
        atlas,
        link=(LinkKind.REVERSES, deal),
    )
    state = exchange.deals[refund]
    facts = replace(exchange.facts(state.deal), linked=None)
    assert not isinstance(state, Committed)
    signed = exchange.signed(state.deal, nova, StatementKind.PROPOSE)
    result = transitions.propose(state, nova.id, signed, facts)  # pyright: ignore[reportArgumentType]
    assert result == Refused(Problem.LINK)


def test_the_salt_protects_the_mandate(atlas: Agent) -> None:
    assert atlas.mandate is not None
    other = atlas.mandate.model_copy(update={"salt": type(SALT)("00" * 32)})
    assert other.hash() != atlas.mandate.hash()
