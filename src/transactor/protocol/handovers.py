"""How an exchange changes the key that signs its receipts.

The old key signs the new one. Agents remember the key that the exchange had
when they joined, and follow the signatures from there. Receipts of every
earlier key stay valid.
"""

from collections.abc import Iterable, Iterator

from transactor.protocol import keys
from transactor.protocol.base import Struct
from transactor.protocol.ids import ExchangeId
from transactor.protocol.keys import (
    InvalidSignatureError,
    PrivateKey,
    PublicKey,
    Token,
)

_PURPOSE = "transactor-key-handover+jws"


class Handover(Struct):
    """The signed statement that one receipt key follows another."""

    exchange: ExchangeId
    before: PublicKey
    after: PublicKey


def hand_over(exchange: ExchangeId, old: PrivateKey, new: PublicKey) -> Token:
    """Sign the new key of the exchange with the old one."""
    return old.sign(
        Handover(exchange=exchange, before=old.public, after=new), _PURPOSE
    )


def later_keys(
    exchange: ExchangeId, start: PublicKey, tokens: Iterable[Token]
) -> tuple[PublicKey, ...]:
    """The keys that came after this one, oldest first.

    Whoever trusts it can trust them.

    One key can sign several, for example if the first new one was lost before
    it was used.
    """
    keys = [start]
    for handover in _genuine(exchange, tokens):
        if handover.before in keys and handover.after not in keys:
            keys.append(handover.after)
    return tuple(keys[1:])


def earlier_keys(
    exchange: ExchangeId, current: PublicKey, tokens: Iterable[Token]
) -> tuple[PublicKey, ...]:
    """The keys that led to this one, newest first."""
    keys = [current]
    for handover in reversed(list(_genuine(exchange, tokens))):
        if handover.after in keys and handover.before not in keys:
            keys.append(handover.before)
    return tuple(keys[1:])


def _genuine(
    exchange: ExchangeId, tokens: Iterable[Token]
) -> Iterator[Handover]:
    for token in tokens:
        try:
            handover = _open(token)
        except InvalidSignatureError:
            continue
        if handover.exchange == exchange:
            yield handover


def _open(token: Token) -> Handover:
    """Signed by the key that it calls the old one."""
    return keys.open_self_signed(
        token, Handover, _PURPOSE, lambda handover: handover.before
    )
