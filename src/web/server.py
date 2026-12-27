"""The dashboard's web server."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import TYPE_CHECKING

import uvicorn


if TYPE_CHECKING:
    from types import FrameType


class DashboardServer(uvicorn.Server):
    """Wait for the exit request, which uvicorn polls for ten times a second."""

    DATE_HEADER_INTERVAL = 1

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self._loop = asyncio.get_running_loop()
        self._exit_requested = asyncio.Event()

    def request_exit(self) -> None:
        # The delay lets the last lines, such as a fatal error, reach the open dashboards.
        self._loop.call_later(0.1, self._exit)

    def _exit(self) -> None:
        self.should_exit = True
        self._exit_requested.set()

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        super().handle_exit(sig, frame)
        # A signal can arrive while the loop sleeps in select(); only this call wakes it.
        self._loop.call_soon_threadsafe(self.request_exit)

    async def main_loop(self) -> None:
        # uvicorn renews the Date header when the tick count is a multiple of ten.
        while not await self.on_tick(0):
            with suppress(TimeoutError):
                await asyncio.wait_for(self._exit_requested.wait(), self.DATE_HEADER_INTERVAL)
