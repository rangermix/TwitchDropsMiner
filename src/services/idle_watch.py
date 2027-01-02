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
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """Apply a changed list now instead of at the next check."""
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
                self.channel = self._announced = None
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
        return channel.login in self._twitch.settings.idle_channels and self._nothing_to_mine()

    @task_wrapper
    async def _run(self) -> None:
        live: list[IdleChannel] = []
        retry_at: dict[str, float] = {}
        failures = 0
        reachable = True
        next_check = 0.0
        while True:
            self._wake.clear()
            logins = self._twitch.settings.idle_channels
            if not logins:
                await self._wake.wait()
                continue
            started = monotonic()
            if started >= next_check and self._nothing_to_mine():
                found = await self._live_channels(logins, live)
                reachable = found is not None
                if found is not None:
                    live = found
                next_check = monotonic() + self.CHECK_INTERVAL
            if self._nothing_to_mine():
                now = monotonic()
                channel = next((
                    ch for ch in live if ch.login in logins and retry_at.get(ch.login, 0) <= now
                ), None)
                if channel is not self.channel:
                    failures = 0
                self._show(channel)
                if channel is not None:
                    if await channel.send_watch():
                        failures = 0
                    # While Twitch is unreachable, a failure says nothing about the channel.
                    elif reachable and self.may_watch(channel):
                        failures += 1
                        if failures >= self.MAX_FAILURES:
                            retry_at[channel.login] = monotonic() + self.RETRY_AFTER
                        else:
                            next_check = 0.0  # An ended stream fails first: read the live state.
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    self._wake.wait(), timeout=max(0, self.TICK - (monotonic() - started))
                )
            if self._wake.is_set():
                next_check = 0.0

    def _show(self, channel: IdleChannel | None) -> None:
        status = self._twitch.gui.status
        if channel is not None:
            text = _.t["status"]["idle_watching"].format(channel=channel.name)
            if channel.id != self._announced:
                self._announced = channel.id
                self._twitch.print(text)
            # The state machine writes its own status after each inventory reload.
            if status.get() != text:
                status.update(text)
        elif self.channel is not None:
            status.update(_.t["gui"]["status"]["idle"])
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
            for login, row in zip(logins, rows, strict=True):
                channel = previous.get(login)
                try:
                    if row.get("errors"):
                        raise ValueError
                    user = row["data"]["user"]
                    if user is None or user["stream"] is None:
                        continue
                    if channel is None:
                        channel = IdleChannel(
                            twitch, id=user["id"], login=login, display_name=user["displayName"]
                        )
                    channel.external_update(user, [])
                except (AttributeError, KeyError, TypeError, ValueError):
                    # Unknown, not offline: keep what the last read said about this channel.
                    if login in previous:
                        live.append(previous[login])
                    continue
                for banned in twitch._channel_service.banned_channels:
                    channel.inherit_ban(banned)
                live.append(channel)
            if live:
                # Not filter_banned_channels(): that replaces the ban list of drop discovery.
                bans = await asyncio.wait_for(
                    twitch.gql_request([channel.ban_gql for channel in live]), timeout=10
                )
                for channel, row in zip(live, bans, strict=True):
                    channel.update_ban_status(row)
        except ExitRequest:
            raise
        except (MinerException, aiohttp.ClientError, TimeoutError,
                AttributeError, KeyError, TypeError, ValueError) as exc:
            # The exception text can hold channel names.
            logger.warning("Idle channel check failed: %s", type(exc).__name__)
            return None
        return [channel for channel in live if not channel.banned]
