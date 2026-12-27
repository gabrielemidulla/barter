"""Protects the server from requests that are too many."""

from collections import OrderedDict
from threading import Lock
import time

_REMEMBERED = 100_000


class RateLimit:
    """Limits how many requests each login can send.

    On average `per_second`, and five seconds' worth at once. Every
    copy of the API counts for itself, so the real limit grows with the
    copies.
    """

    def __init__(self, per_second: int) -> None:
        self._per_second = per_second
        self._most = per_second * 5.0
        self._left: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._lock = Lock()

    def allows(self, login: str) -> bool:
        """Count one request. False if the login sent too many."""
        now = time.monotonic()
        with self._lock:
            left, since = self._left.pop(login, (self._most, now))
            left = min(self._most, left + (now - since) * self._per_second)
            allowed = left >= 1
            self._left[login] = (left - 1 if allowed else left, now)
            if len(self._left) > _REMEMBERED:
                self._left.popitem(last=False)
        return allowed
