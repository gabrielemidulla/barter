"""What must be true before the agent's key signs anything.

The model names the hash of the deal it has seen. We work that hash out again
from the terms and actions themselves. `Agent` also remembers which hashes it
has shown.
"""

from collections.abc import Collection

from transactor.connector.errors import ConnectorError, DishonestError
from transactor.protocol import statements
from transactor.protocol.api import AgentInfo, MandateInfo, TransactionInfo
from transactor.protocol.canonical import Digest
from transactor.protocol.envelope import Party
from transactor.protocol.ids import AgentId, ExchangeId, KeyId, TransactionId
from transactor.protocol.keys import InvalidSignatureError
from transactor.protocol.statements import StatementKind


def check_deal(
    info: TransactionInfo,
    transaction: TransactionId,
    exchange: ExchangeId,
    me: AgentInfo,
) -> TransactionInfo:
    """Checks that the exchange's answer fits together.

    It must also be about this deal and this agent.

    Returns:
        The answer, unchanged.

    Raises:
        DishonestError: One of these is not so.
    """
    envelope = info.envelope
    if not transaction == info.id == envelope.transaction:
        raise DishonestError("The exchange answered with another deal.")
    if envelope.exchange != exchange:
        raise DishonestError("This deal belongs to another exchange.")
    if not _fits(info):
        raise DishonestError("The terms are not the ones in the envelope.")
    party = envelope.party(me.id)
    if party is not None and party.principal != me.principal:
        raise DishonestError("This deal names a wrong owner for this agent.")
    return info


def _fits(info: TransactionInfo) -> bool:
    try:
        return info.content.hash() == info.envelope.content
    except ValueError:
        return False


def who_signed(
    info: TransactionInfo, me: AgentId, my_keys: Collection[KeyId]
) -> dict[AgentId, list[StatementKind]]:
    """What each party has signed, as far as we can tell.

    We know our own keys. Which key belongs to another party, only the exchange
    can say.
    """
    signed: dict[AgentId, list[StatementKind]] = {}
    suggested = None if info.suggestion is None else info.suggestion.hash()
    for signature in info.signatures:
        try:
            statement = statements.check(
                signature.token, signature.key
            ).statement
        except InvalidSignatureError as error:
            raise DishonestError(
                "The exchange showed a signature that is not genuine."
            ) from error
        if statement.envelope != info.envelope.hash():
            raise DishonestError(
                "The exchange showed a signature from another deal."
            )
        if signature.agent == me and signature.key.id not in my_keys:
            raise DishonestError(
                "The exchange showed a signature of yours that is not yours."
            )
        if (
            statement.kind is StatementKind.REJECT
            and statement.suggestion != suggested
        ):
            raise DishonestError(
                "The suggested terms are not the ones that were signed."
            )
        signed.setdefault(signature.agent, []).append(statement.kind)
    if suggested is not None and not any(
        StatementKind.REJECT in actions for actions in signed.values()
    ):
        raise DishonestError(
            "The exchange showed suggested terms that nobody signed."
        )
    return signed


def party_to_sign(info: TransactionInfo, seen: Digest, me: AgentInfo) -> Party:
    """The agent's own party in the deal, if it may sign what it saw.

    Raises:
        ConnectorError: The hash is not from this deal, or the agent is not a
            party to it.
    """
    if info.envelope.hash() != seen:
        raise ConnectorError(
            "This hash is not from this deal. Look at it with"
            " preview_transaction and use the hash shown there. Nothing was"
            " signed."
        )
    party = info.envelope.party(me.id)
    if party is None:
        raise ConnectorError(
            "You are not a party to this deal, so you cannot sign it."
        )
    return party


def check_mandate(info: MandateInfo, me: AgentInfo) -> Digest:
    """The hash of the mandate, once it is checked.

    Raises:
        DishonestError: The mandate is not genuine or not this agent's.
    """
    mandate = info.mandate
    if not info.is_genuine() or (mandate["agent"], mandate["principal"]) != (
        me.id,
        me.principal,
    ):
        raise DishonestError(
            "The exchange sent a mandate that is not this agent's."
        )
    return info.hash
