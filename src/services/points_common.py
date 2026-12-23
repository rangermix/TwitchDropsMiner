"""Helpers shared by the channel points actions of idle watching: bounded id stores and mutation replies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable


# event ids kept for "once per event" and for the results of placed bets, oldest dropped first
EVENTS_KEPT = 200
# the result of an action that never left the request queue
NOT_SENT = "not sent"


def remember(store: dict[str, Any], key: str, value: Any = None) -> None:
    """Add key to an insertion-ordered store and keep only the newest EVENTS_KEPT."""
    store[key] = value
    while len(store) > EVENTS_KEPT:
        del store[next(iter(store))]


def forget(store: dict[str, Any], key: str, value: Any) -> None:
    """Remove key again unless it was stored anew since, with another value."""
    if store.get(key) is value:
        del store[key]


class DispatchGuard:
    """`dispatch_allowed` of one queued single attempt: asks again when its turn in the queue comes.

    passed False after the request ended means that it was never sent.
    """

    def __init__(self, allowed: Callable[[], bool]) -> None:
        self._allowed = allowed
        self.passed = False

    def __call__(self) -> bool:
        self.passed = self._allowed()
        return self.passed


def error_code(response: object, field: str) -> str | None:
    """None when the reply's data.<field> is an object whose error is null or missing, else an error code.

    Any other error value (also an empty object) is a failure: its non-empty string code, else "unknown".
    """
    try:
        result = response["data"][field]  # type: ignore[index]
    except (KeyError, TypeError):
        return "unknown"
    error = result.get("error") if isinstance(result, dict) else True
    if error is None:
        return None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and code else "unknown"
