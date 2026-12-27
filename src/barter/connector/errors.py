"""What can go wrong, in words that the model or a person can act on."""


class ConnectorError(Exception):
    """The request was not carried out. The message is safe to show."""


class ExchangeError(ConnectorError):
    """The exchange refused, and nothing was changed."""

    def __init__(self, problem: str, title: str) -> None:
        super().__init__(f"{title} ({problem})")
        self.problem = problem


class NoReceiptError(ConnectorError):
    """The deal has not ended, or nobody signed it."""


class UnreachableError(ConnectorError):
    """Nobody knows whether the last request arrived.

    Every request can safely be sent again.
    """


class DishonestError(ConnectorError):
    """What the exchange sent contradicts itself or what we know.

    We do not act on it.
    """
