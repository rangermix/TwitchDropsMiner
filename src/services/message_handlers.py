"""
Message handler service for processing websocket updates.

This service handles all websocket message types including drop progress,
drop claims, notifications, stream state changes, and broadcast updates.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from src.config import CALL, GQL_OPERATIONS, State
from src.exceptions import RequestException
from src.i18n import _
from src.utils import task_wrapper


if TYPE_CHECKING:
    from src.config import JsonType
    from src.core.client import Twitch
    from src.models import TimedDrop
    from src.models.channel import Channel, Stream


logger = logging.getLogger("TwitchDrops")


class MessageHandlerService:
    """
    Service responsible for processing websocket messages.

    Handles:
    - Drop progress updates (websocket)
    - Drop claim notifications (websocket)
    - User notifications (websocket)
    - Stream state changes (viewcount, stream-up, stream-down)
    - Broadcast settings updates (game/title changes)
    - Channel update callbacks
    """

    def __init__(self, twitch: Twitch) -> None:
        """
        Initialize the message handler service.

        Args:
            twitch: The Twitch client instance
        """
        self._twitch = twitch

    @task_wrapper
    async def process_stream_state(self, channel_id: int, message: JsonType) -> None:
        """
        Process websocket stream state updates (viewcount, stream-up, stream-down).

        Args:
            channel_id: The channel ID that sent the update
            message: The websocket message payload
        """
        msg_type: str = message["type"]
        channel: Channel | None = self._twitch.channels.get(channel_id)

        if channel is None:
            logger.error(f"Stream state change for a non-existing channel: {channel_id}")
            return

        if msg_type == "viewcount":
            if not channel.online:
                # if it's not online for some reason, set it so
                channel.check_online()
            else:
                if channel.drops_unverified:
                    channel.check_online()  # retry a failed drops read of this stream
                viewers = message["viewers"]
                channel.viewers = viewers
                channel.display()
                # logger.debug(f"{channel.name} viewers: {viewers}")
        elif msg_type == "stream-down":
            channel.set_offline()
        elif msg_type == "stream-up":
            channel.check_online()
        elif msg_type == "commercial":
            # skip these
            pass
        else:
            logger.warning(f"Unknown stream state: {msg_type}")

    @task_wrapper
    async def process_stream_update(self, channel_id: int, message: JsonType) -> None:
        """
        Process websocket broadcast settings updates (game/title changes).

        Args:
            channel_id: The channel ID that sent the update
            message: The websocket message payload containing:
                - channel_id: Channel ID string
                - type: "broadcast_settings_update"
                - channel: Channel login name
                - old_status: Previous stream title
                - status: New stream title
                - old_game: Previous game name
                - game: New game name
                - old_game_id: Previous game ID
                - game_id: New game ID
        """
        channel: Channel | None = self._twitch.channels.get(channel_id)

        if channel is None:
            logger.error(f"Broadcast settings update for a non-existing channel: {channel_id}")
            return

        if message["old_game"] != message["game"]:
            game_change = f", game changed: {message['old_game']} -> {message['game']}"
        else:
            game_change = ""

        logger.log(CALL, f"Channel update from websocket: {channel.name}{game_change}")

        # There's no information about channel tags here, but this event is triggered
        # when the tags change. We can use this to just update the stream data after the change.
        # Use 'check_online' to introduce a delay, allowing for multiple title and tags
        # changes before we update. This eventually calls 'on_channel_update' below.
        channel.check_online()

    def on_channel_update(
        self, channel: Channel, stream_before: Stream | None, stream_after: Stream | None
    ) -> None:
        """
        Called by a Channel when its status is updated (ONLINE, OFFLINE, title/tags change).

        This method determines whether a channel switch is needed based on the
        status change and channel watching eligibility.

        Args:
            channel: The channel that was updated
            stream_before: The previous stream state (None if was offline)
            stream_after: The new stream state (None if now offline)

        Note:
            'stream_before' gets deallocated once this function finishes.
        """
        watching_channel: Channel | None = self._twitch.watching_channel.get_with_default(None)
        is_watching_this: bool = watching_channel is not None and watching_channel == channel
        # While idle watching, the idle loop owns the watch: it picks the next idle channel,
        # and a drop channel goes through CHANNEL_SWITCH, which stops the loop. In side mode
        # (watch_slots 2) the loop has its own second watch and drop mining keeps this one.
        idle = self._twitch.idle_watch
        idle_watching: bool = idle.active and idle.mode != "side"

        # Channel going from OFFLINE to ONLINE
        if stream_before is None and stream_after is not None:
            # an idle-watched channel is never kept for drops; the idle loop handles its restart
            if (
                is_watching_this and not idle_watching
                and self._twitch.is_manual_mode() and not self._twitch.can_keep_watching(channel)
            ):
                self._twitch.change_state(State.CHANNEL_SWITCH)
            elif self._twitch.can_watch(channel) and self._twitch.should_switch_on_channel_update(channel):
                self._twitch.print(_.t["status"]["goes_online"].format(channel=channel.name))
                self._switch_to(channel, idle_watching)
            else:
                logger.info(f"{channel.name} goes ONLINE")
            if idle.active and channel.login in self._twitch.settings.idle_channels:
                idle.poke()

        # Channel going from ONLINE to OFFLINE
        elif stream_before is not None and stream_after is None:
            if is_watching_this:
                self._twitch.print(_.t["status"]["goes_offline"].format(channel=channel.name))
                if idle_watching:
                    self._twitch.idle_watch.poke()
                else:
                    self._twitch.change_state(State.CHANNEL_SWITCH)
            else:
                logger.info(f"{channel.name} goes OFFLINE")

        # Channel staying ONLINE but with updates
        elif stream_before is not None and stream_after is not None:
            drops_status: str = (
                f"(🎁: {stream_before.drops_enabled and '✔' or '❌'} -> "
                f"{stream_after.drops_enabled and '✔' or '❌'})"
            )

            if is_watching_this and idle_watching:
                # The idle channel's title or tags changed; the loop re-checks it (and hands
                # it to drops if it became mineable) without restarting idle watching.
                logger.info(f"{channel.name} status updated {drops_status}")
                self._twitch.idle_watch.poke()
            elif is_watching_this and not self._twitch.can_keep_watching(channel):
                # Watching this channel but can't watch it anymore
                logger.info(f"{channel.name} status updated, switching... {drops_status}")
                self._twitch.change_state(State.CHANNEL_SWITCH)
            elif not is_watching_this:
                # Not watching this channel
                logger.info(f"{channel.name} status updated {drops_status}")
                if self._twitch.can_watch(channel) and self._twitch.should_switch_on_channel_update(channel):
                    self._switch_to(channel, idle_watching)

        # Channel was OFFLINE and stays OFFLINE
        else:
            logger.log(CALL, f"{channel.name} stays OFFLINE")

        channel.display()

    def _switch_to(self, channel: Channel, idle_watching: bool) -> None:
        if idle_watching:
            # watch() would leave the state IDLE and the idle loop would take the watch back
            self._twitch.change_state(State.CHANNEL_SWITCH)
        else:
            self._twitch.watch(channel)

    @task_wrapper
    async def process_drops(self, user_id: int, message: JsonType) -> None:
        """
        Process websocket drop progress and claim updates.

        Args:
            user_id: The user ID that sent the message
            message: The websocket message payload, examples:
                - {"type": "drop-progress", data: {"current_progress_min": 3, "required_progress_min": 10}}
                - {"type": "drop-claim", data: {"drop_instance_id": ...}}
        """
        msg_type: str = message["type"]
        if msg_type not in ("drop-progress", "drop-claim"):
            return

        drop_id: str = message["data"]["drop_id"]
        drop: TimedDrop | None = self._twitch._drops.get(drop_id)
        watching_channel: Channel | None = self._twitch.watching_channel.get_with_default(None)

        if msg_type == "drop-claim":
            if drop is None:
                logger.error(
                    f"Received a drop claim ID for a non-existing drop: {drop_id}\n"
                    f"Drop claim ID: {message['data']['drop_instance_id']}"
                )
                return

            if watching_channel is not None:
                self._twitch._watch_service.stall.websocket(watching_channel, drop, None)
            # A late claim can outlive a channel switch, a pause or an inventory replacement.
            self._twitch.gui.progress.finish_drop(drop)
            claim_id = message["data"]["drop_instance_id"]
            if not drop.is_claimed and (drop.claim_requires_account_link or not drop.auto_claim_enabled):
                drop.defer_claim(claim_id)
                return
            drop.update_claim(claim_id)
            campaign = drop.campaign
            try:
                claimed = await drop.claim()
            except Exception:
                # Completion may have left the re-plan to this claim.
                self._twitch.request_inventory_refresh()
                raise
            if not claimed and not drop.auto_claim_enabled:
                # An inventory refresh may have replaced the model while the claim waited.
                current = self._twitch._drops.get(drop_id)
                if (
                    current is not None and current.campaign.id == campaign.id
                    and not current.is_claimed and current.claim_id in (None, claim_id)
                ):
                    current.defer_claim(claim_id)
                return

            # About 4-20s after claiming the drop, next drop can be started
            # by re-sending the watch payload. We can test for it by fetching the current drop
            # via GQL, and then comparing drop IDs.
            await asyncio.sleep(4)

            if watching_channel is not None:
                for _attempt in range(8):
                    if self._twitch.watching_channel.get_with_default(None) is not watching_channel:
                        break
                    try:
                        context = await asyncio.wait_for(
                            self._twitch.gql_request(
                                GQL_OPERATIONS["CurrentDrop"].with_variables(
                                    {"channelID": str(watching_channel.id)}
                                )
                            ),
                            timeout=5,
                        )
                        drop_data = context["data"]["currentUser"]["dropCurrentSession"]
                    except (RequestException, TimeoutError, KeyError, TypeError):
                        break
                    except Exception:
                        # Do not skip the follow-up below: a failed claim relies on its reload.
                        self._twitch.request_inventory_refresh()
                        raise
                    if not isinstance(drop_data, dict) or drop_data.get("dropID") != drop.id:
                        break
                    await asyncio.sleep(2)

            # An unclaimed finished drop counts as earnable, but watching it earns nothing.
            # Check the drop, not this call: a duplicate event returns False while the first claims.
            if drop.is_claimed and campaign.can_earn(watching_channel):
                # Recheck after the claim and progress polls. A newer watch owns its timer.
                if (
                    self._twitch.watching_channel.get_with_default(None) is watching_channel
                    and self._twitch.gui.progress.finish_drop(drop)
                ):
                    self._twitch.restart_watching()
            else:
                self._twitch.request_inventory_refresh()
            return

        assert msg_type == "drop-progress"
        if drop is not None:
            drop_text = (
                f"{drop.name} ({drop.campaign.game}, "
                f"{message['data']['current_progress_min']}/"
                f"{message['data']['required_progress_min']})"
            )
        else:
            drop_text = "<Unknown>"

        logger.log(CALL, f"Drop update from websocket: {drop_text}")

        if drop is not None and (drop.can_earn(watching_channel) or drop.completion_reported):
            minutes = message["data"]["current_progress_min"]
            if type(minutes) is not int or minutes < 0:
                return
            if watching_channel is not None:
                self._twitch._watch_service.stall.websocket(watching_channel, drop, minutes)
            drop.report_twitch_minutes(minutes)

    @task_wrapper
    async def process_notifications(self, user_id: int, message: JsonType) -> None:
        """
        Process websocket notification updates.

        Handles notification for drop rewards that are ready to claim.

        Args:
            user_id: The user ID that sent the notification
            message: The websocket message payload
        """
        if message["type"] == "create-notification":
            data: JsonType = message["data"]["notification"]
            if data["type"] == "user_drop_reward_reminder_notification":
                self._twitch.request_inventory_refresh()
                await self._twitch.gql_request(
                    GQL_OPERATIONS["NotificationsDelete"].with_variables(
                        {"input": {"id": data["id"]}}
                    )
                )
