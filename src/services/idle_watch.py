"""Opt-in watching of listed channels while nothing can be mined."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from time import monotonic
from typing import TYPE_CHECKING

import aiohttp

from src.api.gql_client import private_gql_discovery
from src.config import GQL_OPERATIONS
from src.exceptions import ExitRequest, MinerException
from src.i18n import _
from src.models.channel import Channel
from src.services.chat_presence import ChatPresence
from src.services.idle_events import IdleEvents
from src.utils import task_wrapper


if TYPE_CHECKING:
    from src.core.client import Twitch
    from src.models.channel import Stream


logger = logging.getLogger("TwitchDrops")


class IdleChannel(Channel):
    """A listed channel. It never becomes `Twitch.watching_channel`, so only Drops use that."""

    __slots__ = ()

    def _watch_current(self, stream: Stream) -> bool:
        return self._twitch._watch_service.idle.may_watch(self)


class IdleWatch:
    """Watches the first live channel in `idle_channels` until Drops select a channel."""

    TICK = 10  # seconds, like the playlist poll of the watch loop
    CHECK_INTERVAL = 120  # seconds between reads of the live state
    MAX_FAILURES = 3
    RETRY_AFTER = 15 * 60  # seconds before a live channel that cannot be watched is tried again

    def __init__(self, twitch: Twitch) -> None:
        self._twitch = twitch
        self.channel: IdleChannel | None = None
        self._announced: int | None = None
        self._status: str | None = None
        self._wake = asyncio.Event()
        self._chat = ChatPresence(twitch, self)
        self._events = IdleEvents(twitch, self)

    def wake(self) -> None:
        """Recheck the idle policy before acting again, even during an in-flight request."""
        self._chat.cancel()
        self._events.cancel()
        if self.channel is not None and self.channel.login not in self._twitch.settings.idle_channels:
            self._show(None)
        self._wake.set()

    async def until_drops(self) -> Channel:
        """Wait for a channel to mine, and watch listed channels in the meantime."""
        watching = self._twitch.watching_channel
        while (channel := watching.get_with_default(None)) is None:
            # Keeps the listed names out of the raw GraphQL log.
            with private_gql_discovery():
                task = asyncio.create_task(self._run())
            try:
                await watching.wait()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                self._show(None)
                self._announced = None
        return channel

    def _nothing_to_mine(self) -> bool:
        twitch = self._twitch
        return (
            twitch.is_mining_time()
            and twitch._inventory_loaded
            # Set while the state machine is still looking for something to mine.
            and not twitch._state_change.is_set()
            and not twitch.watching_channel.has_value()
        )

    def may_watch(self, channel: IdleChannel) -> bool:
        """Whether a request for this channel may still go out."""
        return (
            channel.login in self._twitch.settings.idle_channels
            and self._nothing_to_mine()
            and not self._wake.is_set()
            and not channel.banned
            and not any(ch.id == channel.id for ch in self._twitch._channel_service.banned_channels)
        )

    def may_act(self, channel: IdleChannel, setting: str) -> bool:
        """Recheck consent and the last successful idle watch at dispatch time."""
        return (
            getattr(self._twitch.settings, setting, False) is True
            and channel is self.channel
            and not self._twitch._changing_auth
            and self._twitch._auth_state.logged_in
            and self.may_watch(channel)
        )

    async def _follow(self, channel: IdleChannel | None) -> None:
        self._show(channel)
        try:
            await self._events.follow(channel)
        finally:
            await self._chat.follow(channel)

    @task_wrapper
    async def _run(self) -> None:
        try:
            await self._watch_list()
        finally:
            await self._follow(None)

    async def _watch_list(self) -> None:
        live: list[IdleChannel] = []
        retry_at: dict[str, float] = {}
        attempted: IdleChannel | None = None
        failures = 0
        reachable = True
        next_check = 0.0
        while True:
            self._wake.clear()
            logins = self._twitch.settings.idle_channels
            if not logins:
                live.clear()
                retry_at.clear()
                attempted = self._announced = None
                await self._follow(None)
                await self._wake.wait()
                continue
            started = monotonic()
            if started >= next_check and self._nothing_to_mine():
                # Even if the refresh fails, honour removals and the new priority order.
                previous = {ch.login: ch for ch in live}
                live = [previous[name] for name in logins if name in previous]
                retry_at = {name: at for name, at in retry_at.items() if name in logins and at > started}
                found = await self._live_channels(logins, live)
                if self._wake.is_set() or logins != self._twitch.settings.idle_channels:
                    next_check = 0.0
                    continue
                reachable = found is not None
                if found is not None:
                    live = found
                next_check = monotonic() + self.CHECK_INTERVAL
            now = monotonic()
            channel = next((
                ch for ch in live if retry_at.get(ch.login, 0) <= now and self.may_watch(ch)
            ), None)
            if channel is not self.channel:
                await self._follow(None)
            if channel is not None:
                if channel is not attempted:
                    attempted = channel
                    failures = 0
                if await channel.send_watch() and self.may_watch(channel):
                    failures = 0
                    await self._follow(channel)
                else:
                    await self._follow(None)
                    # While Twitch is unreachable, a failure says nothing about the channel.
                    if reachable and self.may_watch(channel):
                        failures += 1
                        if failures >= self.MAX_FAILURES:
                            retry_at[channel.login] = monotonic() + self.RETRY_AFTER
                            failures = 0
                        else:
                            next_check = 0.0  # An ended stream fails first: read the live state.
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    self._wake.wait(), timeout=max(0, self.TICK - (monotonic() - started))
                )
            if self._wake.is_set():
                next_check = 0.0

    def _show(self, channel: IdleChannel | None) -> None:
        if channel is None and self.channel is None:
            return
        status = self._twitch.gui.status
        if channel is not None:
            text = _.t["status"]["idle_watching"].format(channel=channel.name)
            if channel.id != self._announced:
                self._announced = channel.id
                self._twitch.print(text)
            # The state machine writes its own status after each inventory reload.
            self._status = text
            if status.get() != text:
                status.update(text)
        elif self._status is not None:
            # Never overwrite a newer mining, pause or login status.
            if status.get() == self._status:
                status.update(_.t["gui"]["status"]["idle"])
            self._status = None
        self.channel = channel

    async def _live_channels(
        self, logins: list[str], known: list[IdleChannel],
    ) -> list[IdleChannel] | None:
        """Return the live listed channels in list order, or None without a reliable answer."""
        twitch = self._twitch
        previous = {channel.login: channel for channel in known}
        live: list[IdleChannel] = []
        try:
            rows = await asyncio.wait_for(
                twitch.gql_request([
                    GQL_OPERATIONS["GetStreamInfo"].with_variables({"channel": login})
                    for login in logins
                ]),
                timeout=10,
            )
            if logins != twitch.settings.idle_channels:
                return None
            for login, row in zip(logins, rows, strict=True):
                channel = previous.get(login)
                try:
                    if row.get("errors"):
                        raise ValueError
                    user = row["data"]["user"]
                    if user is None or user["stream"] is None:
                        continue
                    if channel is None or str(channel.id) != user["id"]:
                        channel = IdleChannel(
                            twitch, id=user["id"], login=login, display_name=user["displayName"]
                        )
                    channel.external_update(user, [])
                except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                    # Unknown, not offline: keep what the last read said about this channel.
                    if login not in previous:
                        continue
                    channel = previous[login]
                live.append(channel)
        except ExitRequest:
            raise
        except (MinerException, aiohttp.ClientError, TimeoutError,
                AttributeError, KeyError, TypeError, ValueError) as exc:
            # The exception text can hold channel names.
            logger.warning("Idle channel check failed: %s", type(exc).__name__)
            return None
        if live:
            await self._refresh_bans(live)
        return [channel for channel in live if not channel.banned]

    async def _refresh_bans(self, live: list[IdleChannel]) -> None:
        """Refresh only idle bans. A failed check must not revive an offline stream."""
        try:
            bans = await asyncio.wait_for(
                self._twitch.gql_request([channel.ban_gql for channel in live]), timeout=10
            )
        except ExitRequest:
            raise
        except (MinerException, aiohttp.ClientError, TimeoutError,
                AttributeError, KeyError, TypeError, ValueError) as exc:
            logger.warning("Idle ban check failed: %s", type(exc).__name__)
            bans = []
        self._twitch._channel_service.update_idle_bans(live, bans)
