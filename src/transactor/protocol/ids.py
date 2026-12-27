"""IDs and names.

They are opaque: nothing readable about a person or company.
"""

import re
from typing import Self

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
    """Money outside the exchange: an ISO 4217 code, such as `EUR`."""

    pattern = re.compile(r"[A-Z]{3}")


class AssetId(Text):
    """Something that is issued and counted on the exchange.

    It is written as `name@issuer`. The issuer is part of the ID, so a
    stranger's "credits" are a different asset.
    """

    pattern = re.compile(
        rf"{AssetName.pattern.pattern}@{PrincipalId.pattern.pattern}"
    )

    @classmethod
    def of(cls, issuer: PrincipalId, name: AssetName) -> Self:
        """The ID of the asset with this issuer and name."""
        return cls(f"{name}@{issuer}")

    @property
    def name(self) -> AssetName:
        """The name that the issuer gave it."""
        return AssetName(self.partition("@")[0])

    @property
    def issuer(self) -> PrincipalId:
        """Who issues it."""
        return PrincipalId(self.partition("@")[2])


# Anything that a deal can move.
type AnyAsset = AssetId | Currency


def read_asset(text: str) -> AnyAsset:
    """Read the ID of an asset or a currency.

    Raises:
        ValueError: It is neither.
    """
    return AssetId(text) if "@" in text else Currency(text)
