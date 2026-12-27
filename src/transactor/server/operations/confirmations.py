"""Changes that only an owner can make.

What the owner is shown, and what happens then.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import Connection

from transactor.core.deal import Condition, EscrowRule, PlannedCall, PlannedMove
from transactor.core.ledger import AccountId
from transactor.core.mandates import Mandate
from transactor.protocol.amounts import Amount
from transactor.protocol.changes import (
    AddAgent,
    AddStockSystem,
    ApproveDeal,
    Change,
    ChangeUnits,
    GiveMandate,
    RemoveStockSystem,
    ReplaceLostKey,
    ReviewDeals,
    Revoke,
)
from transactor.protocol.envelope import Envelope
from transactor.protocol.ids import AgentId, AnyAsset, PrincipalId
from transactor.server import errors
from transactor.server.errors import ProblemError
from transactor.server.exchange import Exchange
from transactor.server.operations import assets, people
from transactor.server.operations.people import WaitingDeal
from transactor.server.storage import identity

type Fact = tuple[str, str]


@dataclass(frozen=True, slots=True)
class Question:
    """One thing to confirm, in words.

    Nothing in it can be left out of what the owner sees.
    """

    title: str
    facts: tuple[Fact, ...]
    button: str
    change: Change
    warning: str | None = None


@dataclass(frozen=True, slots=True)
class Done:
    """What the owner sees after a change was made."""

    title: str
    facts: tuple[Fact, ...] = ()


def review(
    exchange: Exchange, principal: PrincipalId, change: Change
) -> tuple[Question, ...]:
    """What the owner is asked.

    Raises ProblemError if the change is not possible at all.
    """
    match change:
        case AddAgent():
            join = people.read_join(exchange, change.code)
            if join.key is None:
                raise errors.invalid("This code is not from an agent.")
            return (
                Question(
                    "Add this agent?",
                    (
                        ("Name", change.name),
                        ("Code", join.code),
                        ("Key", join.key),
                        (
                            "Others can find it",
                            "yes" if change.listed else "no",
                        ),
                    ),
                    "Add the agent",
                    change,
                    "Continue only if the agent's own screen shows the same"
                    " code and key. It will act for you, but can sign nothing"
                    " until you give it a mandate.",
                ),
            )
        case GiveMandate():
            now = _mandate_facts(
                people.plan_mandate(exchange, change.agent, change.mandate)
            )
            before = people.find_mandate(exchange, change.agent)
            old = () if before is None else _mandate_facts(before)
            return (
                Question(
                    "Give this mandate?",
                    (
                        *_agent_facts(exchange, principal, change.agent),
                        *now,
                        *(
                            (f"Until now: {name.lower()}", value)
                            for name, value in old
                        ),
                    ),
                    "Give the mandate",
                    change,
                    "The agent can agree to anything within these limits"
                    " without asking you. It cannot pay with or give away"
                    " anything that has no limit here. Giving back what you got"
                    " in a deal is not limited, if the mandate covers"
                    " refunds.",
                ),
            )
        case Revoke():
            return (
                Question(
                    f"Revoke this agent's {change.item}?",
                    _agent_facts(exchange, principal, change.agent),
                    f"Revoke the {change.item}",
                    change,
                    "Every deal that it signed and that is still open is"
                    " cancelled.",
                ),
            )
        case ReplaceLostKey():
            return (
                Question(
                    "Replace this agent's key?",
                    (
                        *_agent_facts(exchange, principal, change.agent),
                        ("New key", change.key.id),
                    ),
                    "Replace the key",
                    change,
                    "Continue only if the agent's own screen shows the same"
                    " key. Every deal that the old key signed and that is still"
                    " open is cancelled.",
                ),
            )
        case ApproveDeal(deal=wanted):
            found = people.waiting_deals(exchange, principal, wanted)
            if not found:
                raise errors.not_found()
            return tuple(_deal_question(waiting) for waiting in found)
        case ReviewDeals():
            return tuple(
                _deal_question(waiting)
                for waiting in people.waiting_deals(exchange, principal)
            )
        case ChangeUnits(units=units):
            verb = "Issue" if units.change == "issue" else "Remove"
            return (
                Question(
                    f"{verb} these units?",
                    (
                        ("Asset", units.asset),
                        ("Quantity", str(units.quantity)),
                        ("Account", units.account),
                        ("Owner", units.owner or "you"),
                    ),
                    f"{verb} the units",
                    change,
                ),
            )
        case AddStockSystem():
            join = people.read_join(exchange, change.code)
            if join.key is not None:
                raise errors.invalid("This code is from an agent.")
            return (
                Question(
                    "Add this stock system?",
                    (("Code", join.code),),
                    "Add the system",
                    change,
                    "Continue only if that system's own screen shows the same"
                    " code. It can issue and remove your units without asking"
                    " you, and nothing else.",
                ),
            )
        case RemoveStockSystem():
            return (
                Question(
                    "Remove this stock system?",
                    (("Login", change.login),),
                    "Remove it",
                    change,
                ),
            )


def carry_out(
    exchange: Exchange, principal: PrincipalId, change: Change
) -> Done:
    """Make a change that the owner confirmed.

    Raises:
        ProblemError: The change is not possible, or no longer.
    """
    match change:
        case AddAgent():
            agent = people.register_agent(exchange, principal, change)
            return Done(
                "The agent was added.",
                (("Agent", agent.id), ("Name", agent.name)),
            )
        case GiveMandate():
            people.own_agent(exchange, principal, change.agent)
            mandate = people.give_mandate(
                exchange, change.agent, change.mandate
            )
            return Done("The mandate was given.", (("Mandate", mandate.hash),))
        case Revoke():
            people.own_agent(exchange, principal, change.agent)
            people.revoke(exchange, change.agent, change.item)
            return Done(f"The {change.item} was revoked.")
        case ReplaceLostKey():
            people.own_agent(exchange, principal, change.agent)
            key = people.replace_lost_key(exchange, change)
            return Done("The key was replaced.", (("New key", key),))
        case ApproveDeal():
            people.approve(exchange, principal, change.deal)
            return Done("The deal was approved. Tell the agent to try again.")
        case ReviewDeals():
            raise ProblemError(422, "invalid", "Approve each deal on its own.")
        case ChangeUnits():
            assets.change(exchange, principal, change.units)
            return Done(
                "The change is recorded. Opening the same link again repeats"
                " nothing."
            )
        case AddStockSystem():
            login = people.add_stock_system(exchange, principal, change.code)
            return Done("The stock system was added.", (("Login", login),))
        case RemoveStockSystem():
            people.remove_stock_system(exchange, principal, change.login)
            return Done("The stock system was removed.")


def _agent_facts(
    exchange: Exchange, principal: PrincipalId, agent: AgentId
) -> tuple[Fact, ...]:
    people.own_agent(exchange, principal, agent)

    def work(connection: Connection) -> str:
        return identity.find_agents(connection, [agent])[agent].name

    return (("Agent", agent), ("Name", exchange.database.run(work)))


def _mandate_facts(mandate: Mandate) -> tuple[Fact, ...]:
    period = mandate.period.value
    facts = [
        ("Kinds of deal", ", ".join(mandate.templates) or "none"),
        (
            "Counterparties",
            (
                "anyone"
                if mandate.counterparties is None
                else ", ".join(mandate.counterparties)
            ),
        ),
    ]
    for limit in mandate.limits:
        money = (
            f"up to {limit.per_deal} for each deal and {limit.per_period} for"
            f" each {period}"
        )
        if limit.approval_above is not None:
            money += f", asking you above {limit.approval_above}"
        facts.append((f"Limit in {limit.asset}", money))
    if not mandate.limits:
        facts.append(
            ("Limit", "it cannot give anything away or pay for anything")
        )
    return (*facts, ("Ends", _moment(mandate.expires_at)))


def _deal_question(waiting: WaitingDeal) -> Question:
    deal = waiting.deal
    envelope = deal.envelope
    facts: list[Fact] = [
        ("Agent", f"{waiting.name} ({waiting.agent})"),
        (
            "Kind of deal",
            f"{envelope.template.name}, version {envelope.template.version}",
        ),
        (
            "Your side commits",
            _amounts(deal.plan.committed_by(waiting.agent)) or "nothing",
        ),
    ]
    facts += [
        (f"The {party.role}", f"{party.agent}, for {party.principal}")
        for party in envelope.parties
        if party.agent != waiting.agent
    ]
    if envelope.link is not None:
        facts.append(
            ("Linked deal", f"{envelope.link.kind} {envelope.link.transaction}")
        )
    facts += [
        (f"Term: {name}", value) for name, value in _flat(deal.content.terms)
    ]
    steps = (*deal.plan.moves, *deal.plan.calls)
    names = _names(envelope, waiting.agent)
    facts += [
        (f"Step {number}", _step(step, names))
        for number, step in enumerate(steps, 1)
    ]
    facts += [
        ("Condition", _condition(each, names)) for each in deal.plan.conditions
    ]
    facts += [
        ("Deal", envelope.transaction),
        ("Open until", _moment(envelope.expires_at)),
        ("Hash", envelope.hash()),
    ]
    return Question(
        "Approve this deal?",
        tuple(facts),
        "Approve the deal",
        ApproveDeal(deal=people.approval_of(waiting)),
        "Your agent can then sign exactly this deal. The terms may have been"
        " written by the other side.",
    )


def _names(envelope: Envelope, mine: AgentId) -> dict[str, str]:
    """Short words for the parties, so that the steps are easy to read."""
    names: dict[str, str] = {}
    for party in envelope.parties:
        words = f"the {party.role}"
        before = names.get(party.principal)
        names[party.principal] = (
            words if before is None else f"{before} and {words}"
        )
    me = envelope.party(mine)
    return names if me is None else names | {me.principal: "you"}


def _step(step: PlannedMove | PlannedCall, names: Mapping[str, str]) -> str:
    match step:
        case PlannedMove():
            release = "".join(_release(rule, names) for rule in step.escrow)
            issuer = _name(step.asset.issuer, names)
            return (
                f"move {step.quantity} {step.asset.name} (issued by {issuer})"
                f" from {_account(step.source, names)} to"
                f" {_account(step.target, names)}.{release}"
            )
        case PlannedCall():
            details = ", ".join(
                f"{name}: {names.get(value) or _quoted(value)}"
                for name, value in _flat(step.request)
            )
            end = " This cannot be undone." if step.final else ""
            return (
                f"{step.service} does “{step.operation}” with {details}.{end}"
            )


def _release(rule: EscrowRule, names: Mapping[str, str]) -> str:
    signers = " and ".join(_name(signer, names) for signer in rule.signers)
    when = (
        "" if rule.not_before is None else f" from {_moment(rule.not_before)}"
    )
    return (
        f" It goes to escrow. {signers} can release it to"
        f" {_name(rule.to, names)}{when}."
    )


def _condition(condition: Condition, names: Mapping[str, str]) -> str:
    issuer = _name(condition.asset.issuer, names)
    return (
        f"{_account(condition.account, names)} must have at least"
        f" {condition.at_least} {condition.asset.name} (issued by {issuer})."
    )


def _account(account: AccountId, names: Mapping[str, str]) -> str:
    return f"{_name(account.owner, names)} ({account.name})"


def _name(owner: str, names: Mapping[str, str]) -> str:
    return names.get(owner, owner)


def _quoted(value: str) -> str:
    """A party may have written this, so it must not look like our own words."""
    return "“" + value.replace("”", '"') + "”"


def _moment(time: datetime) -> str:
    return f"{time.day} {time:%B %Y, %H:%M} UTC"


def _amounts(amounts: Mapping[AnyAsset, Amount]) -> str:
    return ", ".join(f"{amount} {asset}" for asset, amount in amounts.items())


def _flat(value: Mapping[str, JsonValue], before: str = "") -> Iterable[Fact]:
    """Every value on its own line.

    This way, nothing is hidden in a long block of JSON.
    """
    for name, item in value.items():
        yield from _flat_item(item, f"{before}{name}")


def _flat_item(item: JsonValue, name: str) -> Iterable[Fact]:
    if isinstance(item, dict) and item:
        yield from _flat(item, f"{name}.")
    elif isinstance(item, list) and item:
        for number, each in enumerate(item, 1):
            yield from _flat_item(each, f"{name}.{number}")
    else:
        yield name, "nothing" if item in (None, "", [], {}) else str(item)
