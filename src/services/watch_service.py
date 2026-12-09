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
from typing import TYPE_CHECKING, NoReturn, TypeGuard

from src.config import CALL, GQL_OPERATIONS, WATCH_INTERVAL, State
from src.exceptions import GQLException
from src.i18n import _
from src.models import RewardCampaign
from src.utils import task_wrapper


if TYPE_CHECKING:
    from src.config import JsonType
    from src.core.client import Twitch
    from src.models import DropsCampaign, TimedDrop
    from src.models.channel import Channel


logger = logging.getLogger("TwitchDrops")

# Watching a drop channel this long without authenticated progress is a stall.
STALL_SECONDS = 600
# A stalled channel stays out of drop selection this long while another channel can be mined; each further
# stall without progress in between doubles the hold, up to STALL_HOLD_MAX_SECONDS.
STALL_COOLDOWN_SECONDS = 1800
STALL_HOLD_MAX_SECONDS = 14400


class DropStall:
    """Authenticated drop progress of the channel watched for drops, and the channels held out after a stall.

    Only Twitch's own readings count: CurrentDrop answers and drop-progress or drop-claim messages.
    The local minute estimate never does. The clock is keyed to the channel and its broadcast.
    """

    def __init__(self) -> None:
        self._key: tuple[int, int | None] | None = None
        # watch start or last progress, and the last successful reading
        self._since = 0.0
        self._read_at: float | None = None
        # last authenticated minutes per drop on this channel and broadcast
        self._minutes: dict[str, int] = {}
        # channel id -> end of its hold, and channel id -> its stalls since its last progress
        self._holds: dict[int, float] = {}
        self._stalls: dict[int, int] = {}

    def track(self, channel: Channel | None) -> None:
        """Follow the channel watched for drops (None: none); a new channel or broadcast restarts the clock."""
        key = None if channel is None else (channel.id, channel.broadcast_id)
        if key != self._key:
            self._key = key
            self._since = monotonic()
            self._read_at = None
            self._minutes.clear()

    def _current(self, channel: Channel | None) -> TypeGuard[Channel]:
        return channel is not None and self._key == (channel.id, channel.broadcast_id)

    def reading(self, channel: Channel | None, drop_id: str | None = None, minutes: int = 0) -> None:
        """Record a successful reading; drop_id and minutes only for a drop the channel can earn.

        Progress: the drop's minutes went up, or a drop started reporting.
        """
        if not self._current(channel):
            return
        now = monotonic()
        if self._read_at is None or now - self._read_at > STALL_SECONDS / 2:
            # the first answer, or the first after an outage: time without answers is no stall time
            self._since = now
        self._read_at = now
        if drop_id is None:
            return
        previous = self._minutes.get(drop_id)
        if previous is None or minutes > previous:
            self._since = now
        # the first reading on a channel only starts its clock: after a switch back it is no sign of progress
        if previous is None and self._minutes or previous is not None and minutes > previous:
            self._stalls.pop(channel.id, None)
        self._minutes[drop_id] = minutes

    def claimed(self, channel: Channel | None) -> None:
        """A drop earned on the channel was claimed: progress."""
        if self._current(channel):
            self._since = monotonic()
            self._stalls.pop(channel.id, None)

    def stalled(self) -> bool:
        """No progress for STALL_SECONDS while Twitch answered in the last STALL_SECONDS / 2."""
        now = monotonic()
        return (
            self._key is not None
            and now - self._since >= STALL_SECONDS
            # a Twitch outage or failing reads never count as a stall
            and self._read_at is not None
            and now - self._read_at <= STALL_SECONDS / 2
        )

    def restart(self) -> None:
        """Count the next stall from now."""
        self._since = monotonic()

    def hold(self, channel_id: int) -> None:
        """Hold channel_id out for STALL_COOLDOWN_SECONDS, doubled for each earlier stall since its last progress,
        so a dead channel is not picked again every 30 minutes and flat progress everywhere rotates ever slower."""
        count = self._stalls[channel_id] = self._stalls.get(channel_id, 0) + 1
        self._holds[channel_id] = monotonic() + min(STALL_COOLDOWN_SECONDS * 2 ** (count - 1), STALL_HOLD_MAX_SECONDS)

    def release(self, channel_id: int) -> None:
        """The user picked channel_id: end its hold and its stall count."""
        self._holds.pop(channel_id, None)
        self._stalls.pop(channel_id, None)

    def held(self, channel_id: int) -> bool:
        until = self._holds.get(channel_id)
        if until is not None and monotonic() >= until:
            del self._holds[channel_id]
            until = None
        return until is not None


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
        self.stall = DropStall()

    def can_watch(self, channel: Channel) -> bool:
        """
        Determines if the given channel qualifies as a watching candidate.

        A channel can be watched if:
        - The channel is online
        - Twitch has not reported an active ban for the signed-in account
        - A campaign for a wanted game can be progressed on this channel
        - Drops are enabled, unless the campaign uses a special category
        - It is not held out after a drop stall (see held_out)

        Campaign eligibility enforces the game match, with a cross-category
        exception for participating channels in special-category campaigns.

        Args:
            channel: The channel to evaluate

        Returns:
            True if the channel can be watched, False otherwise
        """
        return self._can_progress(channel) and not self.held_out(channel)

    def held_out(self, channel: Channel) -> bool:
        """Whether a drop stall holds channel out of drop selection: during its cooldown, while
        another channel that is not held can progress one of its campaigns."""
        return self.stall.held(channel.id) and self._has_alternative(channel)

    def _has_alternative(self, channel: Channel) -> bool:
        # only a channel for a campaign this one progresses: a stall never moves drop mining to another
        # game
        campaigns = self._progressable(channel)
        # Manual Mode ends when no channel of its game can be watched (CHANNEL_SWITCH in Twitch._run)
        manual_game = self._twitch._manual_target_game if self._twitch.is_manual_mode() else None
        return any(
            other.id != channel.id
            and not self.stall.held(other.id)
            and (manual_game is None or other.game == manual_game)
            and any(campaign in campaigns for campaign in self._progressable(other))
            for other in self._twitch.channels.values()
        )

    def _can_progress(self, channel: Channel) -> bool:
        return bool(self._progressable(channel))

    def _progressable(self, channel: Channel) -> list[DropsCampaign]:
        wanted_games = self._twitch.wanted_games
        if not wanted_games or not channel.online or channel.banned:
            return []

        return [
            campaign
            for campaign in self._twitch.inventory
            # Respect the user's selection using the campaign's category.
            if campaign.game in wanted_games
            and campaign.can_earn(channel)
            # Special and reward campaigns may progress without the channel's drops flag.
            and campaign.can_progress_on(channel)
        ]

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

        channels = self._twitch._channel_service
        channel_order = channels.get_selection_priority(channel)
        watching_order = channels.get_selection_priority(watching_channel)
        if channel_order != watching_order:
            return channel_order < watching_order
        return channels.prefer_followed_switch(channel, watching_channel)

    def watch(self, channel: Channel, *, update_status: bool = True) -> None:
        """
        Start watching a specific channel.

        Updates GUI elements and sets the watching channel. Optionally prints
        a status message and updates the status bar.

        Args:
            channel: The channel to start watching
            update_status: Whether to print status message and update status bar
        """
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
        self._twitch.gui.clear_drop()
        self.stall.track(None)
        self._twitch.watching_channel.clear()
        self._twitch.gui.channels.clear_watching()
        self._twitch._channel_service.picked_channel_id = None

    def restart_watching(self) -> None:
        """
        Restart the watch loop (forces immediate re-send of watch payload).

        Stops the progress timer and signals the watch loop to restart.
        """
        self._twitch.gui.progress.stop_timer()
        self._twitch._watching_restart.set()

    def _leave_stalled(self, channel: Channel) -> None:
        """Hold a channel without authenticated drop progress out of drop selection and switch away,
        unless no other channel can progress one of its campaigns."""
        self.stall.restart()
        campaign = self._twitch._inventory_service.get_active_campaign(channel)
        drop = campaign.first_drop if campaign is not None else None
        drop_text = f"{drop.name} ({campaign.game})" if campaign is not None and drop is not None else "?"
        minutes = STALL_SECONDS // 60
        if not self._has_alternative(channel):
            logger.info(
                f"No drop progress on {channel.name} for {minutes} minutes ({drop_text}), "
                "but no other channel can progress its campaign: watching on"
            )
            return
        self.stall.hold(channel.id)
        self._twitch.print(
            _.t["status"]["drop_stalled"].format(channel=channel.name, drop=drop_text, minutes=minutes)
        )
        # the normal switch path; should_switch() sees the held channel as one drops cannot use
        self._twitch.change_state(State.CHANNEL_SWITCH)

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
            channel: Channel = await self._twitch.watching_channel.get()

            if not self._twitch.is_mining_time() or not channel.online or channel.banned:
                # if the channel isn't online anymore, we stop watching it
                self.stop_watching()
                continue

            stream = channel._stream
            started = monotonic()
            succeeded: bool = await channel.send_watch()

            if not succeeded:
                logger.log(CALL, f"Watch requested failed for channel: {channel.name}")

            # A ten-second poll fits inside Twitch's rolling segment window.
            await self.watch_sleep(max(0, 10 - (monotonic() - started)))
            if stream is None or not channel._watch_current(stream):
                continue
            if not succeeded:
                # An ended broadcast fails here even if its stream-down event was lost.
                channel.check_online()

            # An idle-watched channel, or one held out after a stall, is not watched for drops.
            self.stall.track(channel if self.can_watch(channel) else None)
            if self.stall.stalled():
                self._leave_stalled(channel)

            # The dashboard stores total remaining time, not an expiring minute timer.
            if succeeded and monotonic() >= next_progress:
                next_progress = monotonic() + interval
                # Reconcile with Twitch on a bounded cadence even if websocket updates stop.
                handled: bool = False

                # Reward campaigns are read from their own progress query, so the
                # CurrentDrop fallback skips them while that query works.
                rewards = [
                    campaign
                    for campaign in self._twitch.inventory
                    if isinstance(campaign, RewardCampaign)
                    and campaign.game in self._twitch.wanted_games
                    and campaign.can_earn(channel)
                ]
                rewards_ok = bool(rewards) and await (
                    self._twitch._inventory_service.refresh_reward_progress(
                        rewards, channel, partial(channel._watch_current, stream)
                    )
                )
                if not channel._watch_current(stream):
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
                    continue
                answered = False
                try:
                    context = await asyncio.wait_for(
                        self._twitch.gql_request(
                            GQL_OPERATIONS["CurrentDrop"].with_variables({"channelID": str(channel.id)})
                        ),
                        timeout=5,
                    )
                    drop_data: JsonType | None = context["data"]["currentUser"][
                        "dropCurrentSession"
                    ]
                    answered = True
                except (GQLException, TimeoutError):
                    drop_data = None

                if not channel._watch_current(stream):
                    continue

                # CurrentDrop never reports a reward campaign, and without a campaign a null answer says
                # nothing: neither is a read, so a reward-only channel keeps its extra-minute cutoff
                if answered and fallback_campaign is not None and not isinstance(fallback_campaign, RewardCampaign):
                    self.stall.reading(channel)
                if drop_data is not None:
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
                        continue
                    if gql_drop is not None and gql_drop.can_earn(channel):
                        gql_drop.update_minutes(drop_data["currentMinutesWatched"])
                        self.stall.reading(channel, drop_data["dropID"], drop_data["currentMinutesWatched"])
                        drop_text: str = (
                            f"{gql_drop.name} ({gql_drop.campaign.game}, "
                            f"{gql_drop.current_minutes}/{gql_drop.required_minutes})"
                        )
                        logger.log(CALL, f"Drop progress from GQL: {drop_text}")
                        handled = True

                # Solution 2: If GQL fails, figure out which campaign we're most likely mining
                # right now, and then bump up the minutes on it's drops
                if not handled:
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
