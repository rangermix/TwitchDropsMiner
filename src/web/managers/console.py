"""Console output manager for logging to web interface."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from src.web.managers.broadcaster import WebSocketBroadcaster


import logging


logger = logging.getLogger("TwitchDrops")


class ConsoleOutputManager:
    """Manages console output display in the web interface.

    Buffers log messages and broadcasts them to connected clients in real-time,
    maintaining a rolling history of recent messages.
    """

    def __init__(
        self, broadcaster: WebSocketBroadcaster, max_lines: int = 1000, *,
        event: str = "console_output", echo: bool = True,
        max_age_seconds: int = 86400, clock: Callable[[], float] = time.time,
    ):
        """event names the socket event of each line; echo also writes each line to the logger.

        Lines older than max_age_seconds (by clock) leave the history.
        """
        self._broadcaster = broadcaster
        self._event = event
        self._echo = echo
        self._max_age = max_age_seconds
        self._clock = clock
        self._buffer: deque[tuple[float, str]] = deque(maxlen=max_lines)
        self._last_collapsible_message: tuple[str, str] | None = None

    def _prune(self) -> None:
        cutoff = self._clock() - self._max_age
        while self._buffer and self._buffer[0][0] < cutoff:
            self._buffer.popleft()
        if not self._buffer:
            # An aged-out line must not suppress the same keyed message later
            self._last_collapsible_message = None

    def print(self, message: str, *, collapse_key: str | None = None) -> None:
        """Print a message to the console output with timestamp.

        Args:
            message: The message to display
            collapse_key: Suppress a consecutive identical keyed message
        """
        self._prune()
        collapsible_message = (
            (collapse_key, message) if collapse_key is not None else None
        )
        if (
            collapsible_message is not None
            and collapsible_message == self._last_collapsible_message
        ):
            return

        # Every emitted message starts a new sequence. Unkeyed messages reset
        # collapsing without changing their existing duplicate behavior.
        self._last_collapsible_message = collapsible_message
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{timestamp}] | {message}"
        self._buffer.append((self._clock(), line))
        asyncio.create_task(self._broadcaster.emit(self._event, {"message": line}))
        if self._echo:
            logger.info(message)

    def get_history(self) -> list[str]:
        """Get the current console history buffer.

        Returns:
            List of timestamped console messages
        """
        self._prune()
        return [line for _, line in self._buffer]
