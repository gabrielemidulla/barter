"""IDs and names. They are opaque: nothing readable about a person or company."""

import re

from transactor.protocol.text import Text


def _id(prefix: str) -> re.Pattern[str]:
    return re.compile(prefix + r"_[0-9A-Za-z]{1,64}")


class ExchangeId(Text):
    pattern = _id("exc")


class TransactionId(Text):
    pattern = _id("txn")


class MessageId(Text):
    pattern = _id("msg")


class AgentId(Text):
    """Permanent. The agent's keys can change, its ID cannot."""

    pattern = _id("agt")


class PrincipalId(Text):
    """The person or company an agent acts for."""

    pattern = _id("prn")


class MandateId(Text):
    pattern = _id("mnd")


class KeyId(Text):
    """The RFC 7638 thumbprint of a public key, so an ID can never point to another key."""

    pattern = re.compile(r"[0-9A-Za-z_-]{43}")


class Name(Text):
    """A short lowercase name, such as `purchase-order`."""

    pattern = re.compile(r"[a-z][a-z0-9-]{0,63}")


class TemplateName(Name): ...


class RoleName(Name): ...


class AssetName(Name): ...


class AccountName(Name): ...


class ServiceName(Name): ...


class Currency(Text):
    """An ISO 4217 code, such as `EUR`."""

    pattern = re.compile(r"[A-Z]{3}")
