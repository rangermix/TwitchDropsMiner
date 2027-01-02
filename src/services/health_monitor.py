"""Optional alerts when the miner needs a Twitch login or stops mining."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from src.services.notification_targets import NotificationTargets


if TYPE_CHECKING:
    from src.core.client import Twitch
    from src.services.discord_service import DiscordNotifier
    from src.services.telegram_service import TelegramNotifier


logger = logging.getLogger("TwitchDrops")


@dataclass
class _Problem:
    """One alert condition: when it began, and whether its alert was delivered."""

    started: float | None = None
    alerted: bool = False


class HealthMonitor:
    """Send one alert when a problem lasts too long, and one when it clears.

    Problems are only tracked inside mining hours (and outside a dashboard pause):
    - ``login``: Twitch login has been needed for ``LOGIN_DELAY`` seconds.
    - ``stalled``: a channel is selected but no watch has succeeded for ``STALL_DELAY``.
    """

    CHECK_INTERVAL = 60
    LOGIN_DELAY = 30 * 60
    STALL_DELAY = 15 * 60
    MESSAGES = {
        "login": (
            "TwitchDropsMiner is not logged in to Twitch. Mining is stopped; check the "
            "dashboard, you may need to sign in again.",
            "Twitch login restored. Mining continues.",
        ),
        "stalled": (
            "Mining has stalled: no successful watch for 15 minutes.",
            "Mining resumed: watching succeeds again.",
        ),
    }

    def __init__(self, twitch: Twitch) -> None:
        self._twitch = twitch
        self._problems = {name: _Problem() for name in self.MESSAGES}
        # Discovery can replace the object without replacing its current broadcast.
        self._watched: tuple[int, int, int] | None = None
        self._watched_since = 0.0

    def _notifiers(self) -> dict[str, TelegramNotifier | DiscordNotifier]:
        return NotificationTargets.enabled(self._twitch, "mining_problems")

    def _watch_key(self) -> tuple[int, int, int] | None:
        twitch = self._twitch
        watched = twitch.watching_channel.get_with_default(None)
        stream = watched._stream if watched is not None and not watched.banned else None
        return (
            (watched.id, stream.broadcast_id, twitch._watch_service.watch_epoch)
            if watched is not None and stream is not None and twitch._auth_state.logged_in else None
        )

    def _last_success(self, key: tuple[int, int, int]) -> float | None:
        success = self._twitch._watch_service.last_watch_success
        return success[2] if success is not None and success[:2] == key[:2] else None

    def _watch_status(self, now: float) -> tuple[bool, bool]:
        """Return (stalled, resumed) for the same watchable broadcast only."""
        key = self._watch_key()
        if key != self._watched:
            self._watched, self._watched_since = key, now
            self._problems["stalled"] = _Problem()
        if key is None:
            return False, False
        last_success = self._last_success(key)
        started = self._problems["stalled"].started
        return (
            now - max(self._watched_since, last_success or 0.0) >= self.STALL_DELAY,
            last_success is not None and started is not None and last_success > started,
        )

    async def _send(self, name: str, resolved: bool) -> bool:
        message = self.MESSAGES[name][resolved]

        async def send(provider: str) -> bool:
            twitch = self._twitch
            if twitch._changing_auth or not twitch.is_mining_time():
                return False
            if name == "login":
                if twitch._auth_state.logged_in != resolved:
                    return False
            else:
                key = self._watch_key()
                if key is None or key != self._watched:
                    return False
                started = self._problems[name].started
                success = self._last_success(key)
                resumed = started is not None and success is not None and success > started
                if resumed != resolved:
                    return False
            notifier = self._notifiers().get(provider)
            if notifier is None:
                return False
            return await notifier.notify_health(message, resolved=resolved)

        results = await asyncio.gather(
            *(send(provider) for provider in self._notifiers()),
            return_exceptions=True,
        )
        return any(result is True for result in results)

    async def check(self, now: float | None = None) -> None:
        """Update every problem and send due alerts."""
        now = monotonic() if now is None else now
        if not self._notifiers() or self._twitch._changing_auth:
            self._watched = None
            self._problems = {name: _Problem() for name in self.MESSAGES}
            return
        if not self._twitch.is_mining_time():
            # Closed hours or a pause: not a problem, and not a recovery either.
            self._watched = None
            self._problems["stalled"] = _Problem()
            if not self._problems["login"].alerted:
                self._problems["login"].started = None
            return
        logged_in = self._twitch._auth_state.logged_in
        await self._update("login", not logged_in, logged_in, self.LOGIN_DELAY, now)
        # A login alert can await network I/O while the selected stream changes.
        if not self._twitch.is_mining_time() or self._twitch._changing_auth:
            return
        stalled, resumed = self._watch_status(now)
        await self._update("stalled", stalled, resumed, 0, now)

    async def _update(self, name: str, present: bool, recovered: bool, delay: float, now: float) -> None:
        problem = self._problems[name]
        if present:
            if problem.started is None:
                problem.started = now
            if not problem.alerted and now - problem.started >= delay:
                problem.alerted = await self._send(name, resolved=False)
        else:
            if problem.alerted and recovered:
                # A failed recovery message is not retried; the problem is gone.
                await self._send(name, resolved=True)
            self._problems[name] = _Problem()

    async def run(self) -> None:
        """Check every minute until cancelled."""
        while True:
            try:
                await self.check()
            except Exception as error:
                logger.warning("Health check failed: %s", type(error).__name__)
            await asyncio.sleep(self.CHECK_INTERVAL)
