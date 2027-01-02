"""
Watch service for managing channel watching and drop progress monitoring.

This service handles the core watching loop that sends watch payloads to Twitch,
monitors drop progress, and determines when to switch channels.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, NoReturn

from src.config import CALL, GQL_OPERATIONS, WATCH_INTERVAL
from src.config.reward_priority import CrossGameRewards
from src.exceptions import RequestException
from src.i18n import _
from src.models import RewardCampaign
from src.services.drop_stall import DropStall
from src.services.idle_watch import IdleWatch
from src.services.manual_channels import ManualChannels
from src.utils import task_wrapper


if TYPE_CHECKING:
    from src.config import JsonType
    from src.core.client import Twitch
    from src.models import TimedDrop
    from src.models.channel import Channel


logger = logging.getLogger("TwitchDrops")


class WatchService:
    """
    Service responsible for watching channels and monitoring drop progress.

    Handles:
    - Starting/stopping channel watching
    - Watch loop that sends periodic watch payloads
    - Drop progress monitoring via GQL and websocket
    - Channel switch eligibility checks
    - Watch loop sleep with restart capability
    """

    def __init__(self, twitch: Twitch) -> None:
        """
        Initialize the watch service.

        Args:
            twitch: The Twitch client instance
        """
        self._twitch = twitch
        self.stall = DropStall(twitch)
        self.idle = IdleWatch(twitch)
        self.watch_epoch = 0
        # Channel, broadcast, and monotonic completion time (read by HealthMonitor).
        self.last_watch_success: tuple[int, int, float] | None = None

    def can_watch(self, channel: Channel, *, drop: TimedDrop | None = None) -> bool:
        """
        Determines if the given channel qualifies as a watching candidate.

        A channel can be watched if:
        - The channel is online
        - Twitch has not reported an active ban for the signed-in account
        - A campaign for a wanted game can be progressed on this channel
        - Drops are enabled, unless the campaign uses a special category

        Campaign eligibility enforces the game match, with a cross-category
        exception for participating channels in special-category campaigns.

        Args:
            channel: The channel to evaluate
            drop: Restrict the check to this drop in the current inventory.

        Returns:
            True if the channel can be watched, False otherwise
        """
        wanted_games, campaigns = ManualChannels.watch_inventory(self._twitch, channel)
        if not wanted_games or not channel.online or channel.banned:
            return False

        if drop is not None:
            # A refresh can replace a displayed drop with a new object under the same ID.
            if self._twitch._drops.get(drop.id) is not drop or drop.campaign not in campaigns:
                return False
            if CrossGameRewards.active(self._twitch.settings) and drop not in drop.campaign.mining_targets:
                return False
            campaigns = [drop.campaign]

        return any(
            # Respect the user's selection using the campaign's category.
            campaign.game in wanted_games
            and (drop if drop is not None else campaign).can_earn(channel)
            # Special and reward campaigns may progress without the channel's drops flag.
            and campaign.can_progress_on(channel)
            for campaign in campaigns
        )

    def should_switch(self, channel: Channel) -> bool:
        """
        Determines if the given channel qualifies as a switch candidate.

        A channel should be switched to if:
        - We're not currently watching anything
        - The currently watched channel can no longer progress a wanted campaign
        - The channel's game has higher priority than the watching channel's game
        - The channel has the same game priority but is ACL-based and watching isn't
        - Same priority and ACL status, but the channel progresses more wanted campaigns

        Args:
            channel: The channel to evaluate as a switch candidate

        Returns:
            True if we should switch to this channel, False otherwise
        """
        watching_channel = self._twitch.watching_channel.get_with_default(None)
        if watching_channel is None or not self.can_watch(watching_channel):
            return True

        if self.stall.defer_return(channel, watching_channel, monotonic()):
            return False

        channels = self._twitch._channel_service
        channel_order = channels.get_selection_priority(channel)
        watching_order = channels.get_selection_priority(watching_channel)
        if channel_order != watching_order:
            return channel_order < watching_order
        return channels.prefer_channel_switch(channel, watching_channel)

    def watch(self, channel: Channel, *, update_status: bool = True) -> None:
        """
        Start watching a specific channel.

        Updates GUI elements and sets the watching channel. Optionally prints
        a status message and updates the status bar.

        Args:
            channel: The channel to start watching
            update_status: Whether to print status message and update status bar
        """
        previous = self._twitch.watching_channel.get_with_default(None)
        if self._twitch._channel_service.picked_channel_id == channel.id or self._twitch.is_manual_mode():
            self.stall.clear()
        if previous is None or previous.id != channel.id:
            self.stall.channel_changed(channel)
            self.watch_epoch += 1
            self.last_watch_success = None
        self._twitch.gui.channels.set_watching(channel)
        self._twitch.watching_channel.set(channel)
        self._twitch._channel_service.record_watch(channel)

        if update_status:
            # Check if manual mode is active for custom status message
            if self._twitch.is_manual_mode() and self._twitch._manual_target_game:
                status_text = f"🎯 Manual Mode: Watching {channel.name} for {self._twitch._manual_target_game.name}"
            else:
                status_text = _.t["status"]["watching"].format(channel=channel.name)
            self._twitch.print(status_text)
            self._twitch.gui.status.update(status_text)

    def stop_watching(self) -> None:
        """
        Stop watching the current channel.

        Clears the watching channel and updates GUI elements.
        """
        self.stall.clear()
        self._twitch.gui.clear_drop()
        if self._twitch.watching_channel.get_with_default(None) is not None:
            self.watch_epoch += 1
        self._twitch.watching_channel.clear()
        self.last_watch_success = None
        self._twitch.gui.channels.clear_watching()
        self._twitch._channel_service.picked_channel_id = None

    def restart_watching(self) -> None:
        """
        Restart the watch loop (forces immediate re-send of watch payload).

        Stops the progress timer and signals the watch loop to restart.
        """
        self._twitch.gui.progress.stop_timer()
        self._twitch._watching_restart.set()
        self.idle.wake()

    async def watch_sleep(self, delay: float) -> None:
        """
        Sleep for a delay that can be interrupted by restart_watching().

        Uses wait_for with a timeout to allow an asyncio.sleep-like behavior
        that can be ended prematurely via the watching restart event.

        Args:
            delay: Time in seconds to sleep
        """
        with suppress(TimeoutError):
            await asyncio.wait_for(self._twitch._watching_restart.wait(), timeout=delay)
        self._twitch._watching_restart.clear()

    @task_wrapper(critical=True)
    async def watch_loop(self) -> NoReturn:
        """
        Main watch loop that sends watch payloads and monitors drop progress.

        Poll HLS within the rolling playlist window. Minute telemetry is throttled
        by Channel, and the existing progress fallback keeps its minute cadence.
        """
        interval = WATCH_INTERVAL.total_seconds()
        next_progress = monotonic() + 20

        while True:
            channel: Channel = await self.idle.until_drops()

            if not self._twitch.is_mining_time() or not channel.online or channel.banned:
                # if the channel isn't online anymore, we stop watching it
                self.stop_watching()
                continue

            epoch = self.watch_epoch
            stream = channel._stream
            started = monotonic()
            succeeded: bool = await channel.send_watch()

            if epoch != self.watch_epoch:
                continue
            if succeeded and stream is not None and channel._watch_current(stream):
                self.last_watch_success = (channel.id, stream.broadcast_id, monotonic())
            elif not succeeded:
                self.stall.interrupt()
                logger.log(CALL, f"Watch requested failed for channel: {channel.name}")

            # A ten-second poll fits inside Twitch's rolling segment window.
            await self.watch_sleep(max(0, 10 - (monotonic() - started)))
            if epoch != self.watch_epoch or stream is None or not channel._watch_current(stream):
                self.stall.interrupt()
                continue
            if not succeeded:
                # An ended broadcast fails here even if its stream-down event was lost.
                channel.check_online()
            if (previous := self.stall.watch_result(channel, succeeded, monotonic())) is not None:
                self._twitch.watch(previous)
                continue

            # The dashboard stores total remaining time, not an expiring minute timer.
            if succeeded and monotonic() >= next_progress:
                next_progress = monotonic() + interval
                # Reconcile with Twitch on a bounded cadence even if websocket updates stop.
                handled: bool = False

                # Reward campaigns are read from their own progress query, so the
                # CurrentDrop fallback skips them while that query works.
                wanted_games, campaigns = ManualChannels.watch_inventory(self._twitch, channel)
                rewards = [
                    campaign
                    for campaign in campaigns
                    if isinstance(campaign, RewardCampaign)
                    and campaign.game in wanted_games
                    and campaign.can_earn(channel)
                    and campaign.can_progress_on(channel)
                ]
                rewards_ok = bool(rewards) and await (
                    self._twitch._inventory_service.refresh_reward_progress(
                        rewards, channel, partial(channel._watch_current, stream)
                    )
                )
                if epoch != self.watch_epoch or not channel._watch_current(stream):
                    self.stall.interrupt()
                    continue

                # Solution 1: use GQL to query for the currently mined drop status
                progress_snapshot = {
                    drop_id: (drop, drop.campaign.progress_revision)
                    for drop_id, drop in self._twitch._drops.items()
                }
                fallback_campaign = self._twitch._inventory_service.get_active_campaign(
                    channel, exclude_rewards=rewards_ok
                )
                fallback_revision = (
                    fallback_campaign.progress_revision if fallback_campaign is not None else None
                )
                if rewards_ok and fallback_campaign is None:
                    self.stall.clear()
                    continue
                drop_data: JsonType | None = None
                with suppress(RequestException, TimeoutError):
                    context = await asyncio.wait_for(
                        self._twitch.gql_request(
                            GQL_OPERATIONS["CurrentDrop"].with_variables({"channelID": str(channel.id)})
                        ),
                        timeout=5,
                    )
                    # A missing session (including a null currentUser) is not a flat reading.
                    with suppress(KeyError, TypeError):
                        drop_data = context["data"]["currentUser"]["dropCurrentSession"]

                if epoch != self.watch_epoch or not channel._watch_current(stream):
                    self.stall.interrupt()
                    continue

                if isinstance(drop_data, dict) and isinstance(drop_data.get("dropID"), str):
                    gql_drop: TimedDrop | None = self._twitch._drops.get(drop_data["dropID"])
                    previous = progress_snapshot.get(drop_data["dropID"])
                    if (
                        previous is not None and previous[0] is not gql_drop
                        or gql_drop is not None and (
                            previous is None
                            or previous[1] != gql_drop.campaign.progress_revision
                        )
                    ):
                        # A newer observation or inventory replaced this request's state.
                        # Do not turn the discarded response into an estimated minute.
                        self.stall.interrupt()
                        continue
                    minutes = drop_data.get("currentMinutesWatched")
                    if (
                        gql_drop is not None and type(minutes) is int and minutes >= 0
                        and (gql_drop.can_earn(channel) or gql_drop.completion_reported)
                    ):
                        if minutes != gql_drop.real_current_minutes:
                            self.stall.interrupt()
                        gql_drop.report_twitch_minutes(minutes)
                        alternative = self.stall.alternative(channel, gql_drop, minutes, monotonic())
                        if alternative is not None:
                            # As in a live channel callback, apply the checked target without
                            # yielding to a generic selection that could pick another drop.
                            self._twitch.watch(alternative)
                        drop_text: str = (
                            f"{gql_drop.name} ({gql_drop.campaign.game}, "
                            f"{gql_drop.current_minutes}/{gql_drop.required_minutes})"
                        )
                        logger.log(CALL, f"Drop progress from GQL: {drop_text}")
                        handled = True

                # Solution 2: If GQL fails, figure out which campaign we're most likely mining
                # right now, and then bump up the minutes on it's drops
                if not handled:
                    self.stall.interrupt()
                    active_campaign = self._twitch._inventory_service.get_active_campaign(
                        channel, exclude_rewards=rewards_ok
                    )
                    if active_campaign is not None:
                        if (
                            active_campaign is not fallback_campaign
                            or active_campaign.progress_revision != fallback_revision
                        ):
                            continue
                        active_campaign.bump_minutes(channel)
                        # NOTE: This usually gets overwritten below
                        drop_text = f"Unknown drop ({active_campaign.game})"
                        if (active_drop := active_campaign.first_drop) is not None:
                            active_drop.display()
                            drop_text = (
                                f"{active_drop.name} ({active_drop.campaign.game}, "
                                f"{active_drop.current_minutes}/{active_drop.required_minutes})"
                            )
                        logger.log(CALL, f"Drop progress from active search: {drop_text}")
                        handled = True
                    else:
                        logger.log(CALL, "No active drop could be determined")
