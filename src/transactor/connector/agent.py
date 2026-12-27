"""What one agent can do at the exchange.

The MCP tools are a thin layer over this.
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from datetime import datetime, timedelta
import logging
import time
from typing import Literal

import httpx2
from pydantic import JsonValue

from transactor.connector import checks, mailbox
from transactor.connector.agent_folder import AgentFolder, Known, Records
from transactor.connector.client import Client
from transactor.connector.errors import (
    ConnectorError,
    DishonestError,
    ExchangeError,
    NoReceiptError,
    UnreachableError,
)
from transactor.connector.login import Login
from transactor.connector.mailbox import Mailbox, News
from transactor.connector.views import deals as views_deals
from transactor.connector.views.deals import ENDED, DealSummary, DealView
from transactor.protocol import canonical, receipts, statements
from transactor.protocol import handovers as protocol_handovers
from transactor.protocol.api import (
    AgentInfo,
    BalanceInfo,
    CreateTransaction,
    HandIn,
    MandateInfo,
    ReceiptInfo,
    RequestId,
    SignTransaction,
    StateName,
    TemplateInfo,
    TransactionInfo,
)
from transactor.protocol.canonical import Digest, Salt
from transactor.protocol.envelope import Link, Suggestion
from transactor.protocol.ids import (
    AgentId,
    RoleName,
    TemplateName,
    TransactionId,
)
from transactor.protocol.keys import InvalidSignatureError, PublicKey
from transactor.protocol.receipts import Receipt
from transactor.protocol.statements import AGREEING, Signer, StatementKind

_LONGEST_PAUSE = 1.0
_TRY_LATER = frozenset(
    {"busy", "too-many-requests", "closed", "not-recovering"}
)
_CLOCKS_DIFFER = timedelta(minutes=5)
_log = logging.getLogger(__name__)


class Agent:
    """One agent at its exchange: it reads deals and signs them."""

    def __init__(
        self,
        client: Client,
        signer: Signer,
        home: Records,
        known: Known,
        me: AgentInfo,
        *,
        new_salt: Callable[[], Salt] = Salt.random,
        clock: Callable[[], datetime] = mailbox.real_time,
        can_wait: bool = True,
    ) -> None:
        """Without `can_wait`, it never waits for others.

        In a simulation, nothing happens while an agent takes its turn.
        """
        self.now = clock
        self._can_wait = can_wait
        self._client = client
        self._signer = signer
        self._home = home
        self._known = known
        self._new_salt = new_salt
        self.me = me
        self.mailbox = Mailbox(client, signer, home, known, me, clock=clock)
        self._shown: set[Digest] = set()
        self._handed_in: set[TransactionId] = set()
        self._recovery: Digest | None = None

    def news(self, wait_seconds: float) -> News:
        """What others did. If there is nothing, waits up to this long."""
        return self.mailbox.news(wait_seconds if self._can_wait else 0)

    def templates(self) -> tuple[TemplateInfo, ...]:
        """The kinds of deal that the exchange offers, in every version."""
        return self._client.templates()

    def template(
        self, name: TemplateName, version: int | None = None
    ) -> TemplateInfo:
        """The newest version, unless you name another."""
        found = [
            each
            for each in self.templates()
            if each.name == name and version in (None, each.version)
        ]
        if not found:
            raise ConnectorError(
                "There is no such kind of deal. list_templates shows them all."
            )
        return max(found, key=lambda each: each.version)

    def agents(self) -> tuple[AgentInfo, ...]:
        """The agents that are on the exchange."""
        return self._client.agents()

    def balances(self) -> tuple[BalanceInfo, ...]:
        """What the owner has on the exchange."""
        return self._client.balances()

    def mandate(self) -> MandateInfo | None:
        """What the owner allows, or None if that is nothing yet."""
        try:
            info = self._client.mandate()
        except ExchangeError as error:
            if error.problem == "not-found":
                return None
            raise
        checks.check_mandate(info, self.me)
        return info

    def deals(
        self,
        scope: Literal["mine", "public"],
        states: Sequence[StateName],
        after: int,
        *,
        initiator: AgentId | None = None,
        limit: int = 50,
    ) -> tuple[list[DealSummary], int | None]:
        """A page of deals, and the `after` of the next page or None."""
        found = self._client.find(
            scope, states, after, limit=limit, initiator=initiator
        )
        return [self.summary(info) for info in found.items], found.next

    def summary(self, info: TransactionInfo) -> DealSummary:
        """A deal in the short form for lists."""
        return views_deals.summarise(info, self.me.id, self._known.exchange_url)

    def create(
        self,
        request: RequestId,
        template: TemplateName,
        terms: dict[str, JsonValue],
        others: Mapping[RoleName, AgentId],
        *,
        expires_after_seconds: int | None = None,
        link: Link | None = None,
        version: int | None = None,
    ) -> DealView:
        """Drafts a deal. Nobody else sees it yet.

        Raises:
            ConnectorError: The terms cannot be signed, or the exchange refused.
            DishonestError: The exchange's answer does not fit together.
        """
        wanted = CreateTransaction(
            request=request,
            template=template,
            version=version,
            terms=terms,
            others=dict(others),
            expires_after_seconds=expires_after_seconds,
            link=link,
        )
        _check_terms(terms)
        info = self._client.create(wanted)
        return self._view(
            checks.check_deal(info, info.id, self._known.exchange, self.me)
        )

    def look(self, transaction: TransactionId) -> DealView:
        """Reads a deal and checks it. After this, its hash may be signed."""
        return self._view(self._read(transaction))

    def propose(self, transaction: TransactionId, seen: Digest) -> DealView:
        """Signs a draft, which sends it to the other parties.

        `seen` is the hash of the deal as it was shown.
        """
        return self._view(self._sign(transaction, seen, StatementKind.PROPOSE))

    def accept(self, transaction: TransactionId, seen: Digest) -> DealView:
        """Signs an offer. `seen` is the hash of the deal as it was shown."""
        return self._view(self._sign(transaction, seen, StatementKind.ACCEPT))

    def reject(
        self,
        transaction: TransactionId,
        seen: Digest,
        terms: dict[str, JsonValue] | None = None,
    ) -> DealView:
        """Signs a refusal. `terms` are a suggestion that binds nobody."""
        if terms is not None:
            _check_terms(terms)
        suggestion = (
            None
            if terms is None
            else Suggestion(terms=terms, salt=self._new_salt())
        )
        return self._view(
            self._sign(transaction, seen, StatementKind.REJECT, suggestion)
        )

    def commit(
        self, transaction: TransactionId, seen: Digest, wait_seconds: float
    ) -> DealView:
        """Starts the commit, and waits a little for its end."""
        info = self._sign(transaction, seen, StatementKind.COMMIT)
        wait = wait_seconds if self._can_wait else 0
        deadline, pause = time.monotonic() + wait, 0.1
        while info.state == "committing" and time.monotonic() < deadline:
            time.sleep(pause)
            pause = min(pause * 1.5, _LONGEST_PAUSE)
            info = self._read(transaction)
        return self._view(info)

    def back_out(self, transaction: TransactionId, seen: Digest) -> DealView:
        """Throws a draft away, or withdraws from a deal.

        A deal that is cancelled or rolled back is returned as it is.

        Raises:
            ConnectorError: The commit has started or is done.
        """
        info = self._read(transaction)
        checks.party_to_sign(info, seen, self.me)
        match info.state:
            case "draft":
                answer = self._client.discard(transaction)
                info = checks.check_deal(
                    answer, transaction, self._known.exchange, self.me
                )
            case "proposed" | "accepted":
                info = self._sign(transaction, seen, StatementKind.WITHDRAW)
            case "cancelled" | "rolled-back":
                pass
            case "committed":
                raise ConnectorError(self._how_to_refund(info))
            case "committing" | "stuck":
                raise ConnectorError(
                    "The commit has started, so nobody can withdraw any more."
                    " Look again later."
                )
        return self._view(info)

    def receipt(
        self, transaction: TransactionId
    ) -> tuple[Receipt, ReceiptInfo, str]:
        """Checked and saved. What was saved once is never replaced."""
        info = self._home.kept_receipt(transaction) or self._ask_for_receipt(
            transaction
        )
        if not self._trusts(info.key):
            raise DishonestError(
                "The receipt is signed with a key that does not follow from the"
                " one that the exchange had when you joined."
            )
        try:
            receipt = receipts.verify(info.token, info.key, info.content)
        except InvalidSignatureError as error:
            raise DishonestError(
                f"The receipt is not valid: {error}."
            ) from error
        signed = self._home.kept_deal(transaction)
        if receipt.envelope.transaction != transaction or (
            signed is not None and signed.envelope != receipt.envelope
        ):
            raise DishonestError(
                "The receipt is about another deal than the one you signed."
            )
        my_keys = self._home.my_keys()
        if any(
            each.agent == self.me.id and each.key.id not in my_keys
            for each in receipt.signatures
        ):
            raise DishonestError(
                "The receipt has a signature of yours that is not yours."
            )
        self._home.keep_receipt(transaction, info)
        return receipt, info, str(self._home.receipt_file(transaction))

    def _trusts(self, key: PublicKey) -> bool:
        known = self._known
        if key in (known.exchange_key, *known.later_keys):
            return True
        handovers = self._client.exchange().handovers
        later = protocol_handovers.later_keys(
            known.exchange, known.exchange_key, handovers
        )
        if key not in later:
            return False
        self._known = known.model_copy(update={"later_keys": later})
        self._home.remember(self._known)
        return True

    def hand_in(self) -> int:
        """Sends the exchange what it may have lost in a restore.

        This is needed after the exchange was restored from a backup. Returns
        how many deals were sent. Each one is sent once for every restore.
        """
        info = self._client.exchange()
        if info.recovery != self._recovery:
            self._recovery = info.recovery
            self._handed_in.clear()
        since = info.recovering_from
        if since is None:
            return 0
        sent = 0
        for transaction, item in self._kept_since(since):
            if transaction in self._handed_in:
                continue
            try:
                self._client.hand_in(item)
            except UnreachableError:
                return sent
            except ExchangeError as error:
                if error.problem in _TRY_LATER:
                    return sent
                _log.warning(
                    "The exchange did not take %s: %s", transaction, error
                )
            else:
                sent += 1
            self._handed_in.add(transaction)
        return sent

    def _kept_since(
        self, since: datetime
    ) -> Iterator[tuple[TransactionId, HandIn]]:
        for transaction in self._home.receipts():
            try:
                info = self._home.kept_receipt(transaction)
                ended_at = (
                    info
                    and receipts.verify(
                        info.token, info.key, info.content
                    ).ended_at
                )
            except (ConnectorError, InvalidSignatureError) as error:
                _log.warning(
                    "The saved receipt of %s cannot be used: %s",
                    transaction,
                    error,
                )
                continue
            # The clocks of the exchange's servers can differ a little.
            if ended_at is not None and ended_at >= since - _CLOCKS_DIFFER:
                yield transaction, HandIn(receipt=info)
        for transaction in self._home.open_deals():
            deal = self._home.kept_deal(transaction)
            if deal is not None:
                yield transaction, HandIn(unfinished=deal)

    def _ask_for_receipt(self, transaction: TransactionId) -> ReceiptInfo:
        try:
            return self._client.receipt(transaction)
        except ExchangeError as error:
            if error.problem == "not-found":
                raise NoReceiptError(
                    "There is no receipt. Only a signed deal that has ended has"
                    " one."
                ) from error
            raise

    def collect_receipts(self) -> int:
        """Fetches the receipts of deals that ended in the meantime.

        These are deals that ended while the model was doing something else.
        Returns how many receipts were saved.
        """
        found = 0
        for transaction in list(self._home.open_deals()):
            try:
                info = self._read(transaction)
                if info.state not in ENDED:
                    continue
                if info.signatures:
                    self.receipt(transaction)
                    found += 1
                else:
                    self._home.forget_deal(
                        transaction
                    )  # Our signature never counted.
            except UnreachableError:
                return found
            except ConnectorError as error:
                _log.warning("No receipt for %s yet: %s", transaction, error)
        return found

    def _read(self, transaction: TransactionId) -> TransactionInfo:
        info = self._client.read(transaction)
        return checks.check_deal(
            info, transaction, self._known.exchange, self.me
        )

    def _sign(
        self,
        transaction: TransactionId,
        seen: Digest,
        kind: StatementKind,
        suggestion: Suggestion | None = None,
    ) -> TransactionInfo:
        info = self._read(transaction)
        checks.party_to_sign(info, seen, self.me)
        signed_before = self._who_signed(info)
        if kind in signed_before.get(self.me.id, []):
            # Done before. Repeating a call returns the existing result.
            return info
        if (
            kind is StatementKind.COMMIT
            and not signed_before.keys() >= info.envelope.agents
        ):
            # The exchange would refuse, but it could keep our signature and use
            # it later.
            raise ConnectorError(
                "Not everyone has agreed to this deal yet. Nothing was signed."
            )
        if seen not in self._shown:
            raise ConnectorError(
                "You have not looked at this deal yet. Read it with"
                " preview_transaction first."
            )
        signed = statements.sign(
            self._signer,
            seen,
            kind,
            mandate=self._mandate() if kind in AGREEING else None,
            suggestion=None if suggestion is None else suggestion.hash(),
        )
        # Saved first, so that its receipt is fetched even if we stop right
        # after sending.
        if kind in AGREEING:
            self._home.keep_deal(info)
        answer = self._client.sign(
            transaction,
            SignTransaction(token=signed.token, suggestion=suggestion),
        )
        return checks.check_deal(
            answer, transaction, self._known.exchange, self.me
        )

    def _mandate(self) -> Digest:
        try:
            return checks.check_mandate(self._client.mandate(), self.me)
        except ExchangeError as error:
            if error.problem == "not-found":
                raise ConnectorError(
                    "You have no mandate, so you cannot agree to anything yet."
                    " Your owner can give you one: transactor give-mandate"
                    f" {self.me.id}"
                ) from error
            raise

    def _view(self, info: TransactionInfo) -> DealView:
        if (
            info.state in ENDED
            and info.signatures
            and info.envelope.party(self.me.id)
        ):
            # The deal has ended either way. If this fails, the receipt is
            # fetched later.
            with suppress(ExchangeError, UnreachableError, NoReceiptError):
                self.receipt(info.id)
        view = views_deals.show(
            info, self.me.id, self._who_signed(info), self._known.exchange_url
        )
        self._shown.add(view.hash)
        return view

    def _who_signed(
        self, info: TransactionInfo
    ) -> dict[AgentId, list[StatementKind]]:
        return checks.who_signed(info, self.me.id, self._home.my_keys())

    def _how_to_refund(self, info: TransactionInfo) -> str:
        signed = info.envelope.template
        for template in self._client.templates():
            if (template.name, template.version) == (
                signed.name,
                signed.version,
            ):
                if template.reversed_by is None:
                    break
                return (
                    "This deal is committed, so it cannot be withdrawn. To"
                    f" give things back, create a '{template.reversed_by}'"
                    f" transaction with a link of kind 'reverses' to {info.id}."
                )
        return "This deal is committed, and this kind of deal has no refund."


def _check_terms(terms: dict[str, JsonValue]) -> None:
    try:
        canonical.canonical_json(terms)
    except ValueError as error:
        raise ConnectorError(
            f"These terms cannot be signed: {error}."
        ) from error


def open_agent(
    home: AgentFolder,
    http: httpx2.Client,
    *,
    clock: Callable[[], datetime] = mailbox.real_time,
) -> Agent:
    """The agent that is kept in the folder, ready to use.

    Raises:
        ConnectorError: It has not joined, or its owner has not added it.
    """
    known = home.known()
    if known is None:
        raise ConnectorError(
            "This agent has not joined an exchange yet. Run: transactor join"
        )
    login = Login(
        http, known.login_issuer, known.login_client, home.login_key()
    )
    client = Client(http, known.exchange_url, login)
    if known.agent is None:
        try:
            known = known.model_copy(update={"agent": client.me()})
        except ExchangeError as error:
            raise ConnectorError(
                "This agent's owner has not added it yet. Run: transactor join"
            ) from error
        home.remember(known)
    assert known.agent is not None  # noqa: S101
    return Agent(
        client, home.signing_key(), home, known, known.agent, clock=clock
    )
