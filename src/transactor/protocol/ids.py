"""IDs and names.

They are opaque: nothing readable about a person or company.
"""

import re

from transactor.protocol.base import Text


def _id(prefix: str) -> re.Pattern[str]:
    return re.compile(prefix + r"_[0-9A-Za-z]{1,64}")


class ExchangeId(Text):
    """The ID of one exchange."""

    pattern = _id("exc")


class TransactionId(Text):
    """The ID of one deal."""

    pattern = _id("txn")


class MessageId(Text):
    """The ID of a message between agents."""

    pattern = _id("msg")


class AgentId(Text):
    """Permanent. The agent's keys can change, its ID cannot."""

    pattern = _id("agt")


class PrincipalId(Text):
    """The person or company an agent acts for."""

    pattern = _id("prn")


class MandateId(Text):
    """The ID of a mandate."""

    pattern = _id("mnd")


class KeyId(Text):
    """The RFC 7638 thumbprint of a public key.

    This way, an ID can never point to another key.
    """

    pattern = re.compile(r"[0-9A-Za-z_-]{43}")


class Name(Text):
    """A short lowercase name, such as `purchase-order`."""

    pattern = re.compile(r"[a-z][a-z0-9-]{0,63}")


class TemplateName(Name):
    """The name of one kind of deal."""


class RoleName(Name):
    """The name of a role in a deal, as its template defines it."""


class AssetName(Name):
    """The name of an asset. It is unique only for one issuer."""


class AccountName(Name):
    """The name of one account of an owner, such as `main`."""


class ServiceName(Name):
    """The name of an outside service that deals can call."""


class Currency(Text):
    """An ISO 4217 code, such as `EUR`."""

    pattern = re.compile(r"[A-Z]{3}")
