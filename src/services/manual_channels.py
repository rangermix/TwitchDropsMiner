"""One-off channel picks for games excluded from automatic fallback."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.config import State
from src.models.channel import Channel
from src.models.game import Game
from src.models.reward_campaign import RewardCampaign
from src.services.stream_selector import StreamSelector


if TYPE_CHECKING:
    from src.core.client import Twitch
    from src.models.campaign import DropsCampaign


class ManualChannels:
    """Browse one game's channels without subscribing or changing the automatic queue."""

    def __init__(self, twitch: Twitch):
        self._twitch = twitch
        self.games: dict[int, Game] = {}
        self._lookup: asyncio.Task[list[Channel]] | None = None
        self._revision = 0

    def invalidate(self) -> None:
        """An earlier request must not undo a later selection, pause or reset."""
        self._revision += 1

    def excludes(self, game: Game) -> bool:
        """The explicit Mining list wins, using the same matching rules as fallback."""
        settings = self._twitch.settings
        return (
            game.name.casefold() in {name.casefold() for name in getattr(settings, "excluded_games", [])}
            and game.name.lower() not in {name.lower() for name in settings.games_to_watch}
        )

    def campaigns(self, game: Game | None = None) -> list[DropsCampaign]:
        settings = self._twitch.settings
        if not getattr(settings, "excluded_games", []) or getattr(settings, "priority_list_only", True) is not False:
            return []
        now = datetime.now(UTC)
        return [
            campaign for campaign in self._twitch.inventory
            if (game is None or campaign.game == game) and self.excludes(campaign.game)
            and campaign.can_earn()
            and any(StreamSelector.iter_wanted_drop_benefits(campaign.drops, settings.mining_benefits, now))
        ]

    def refresh(self) -> None:
        games = {campaign.game.id: campaign.game for campaign in self.campaigns()}
        if games != self.games:
            self.games = games
            self._twitch.gui.broadcast_manual_mode_change(self._twitch.get_manual_mode_info())

    @staticmethod
    def watch_inventory(twitch: Twitch, channel: Channel) -> tuple[list[Game], list[DropsCampaign]]:
        """Only the selected channel may use the exception, including progress lookups."""
        game = getattr(twitch, "_manual_excluded_game", None)
        if isinstance(game, Game) and channel == twitch._manual_target_channel:
            # The campaign checks the streamed category, including special-event ACLs.
            return [game], twitch.manual_channels.campaigns(game)
        return twitch.wanted_games, twitch.inventory

    def _available(self, game_id: int) -> bool:
        twitch = self._twitch
        return (
            game_id in self.games and twitch._inventory_loaded and not twitch._changing_auth
            and twitch._state in (State.IDLE, State.CHANNEL_SWITCH) and twitch.is_mining_time()
            and not twitch._games_update_pending and not twitch._inventory_refresh_pending
        )

    async def lookup(self, game_id: int, channel_id: int | None = None) -> list[Channel] | None:
        """Recheck on selection. Never trust a prior preview or a client-provided channel."""
        if self._lookup is not None or not self._available(game_id):
            return None
        twitch = self._twitch
        revision = self._revision
        task = self._lookup = asyncio.create_task(self._discover(self.games[game_id]))
        twitch._channel_tasks.add(task)
        try:
            async with asyncio.timeout(25):
                found = await task
        finally:
            twitch._channel_tasks.discard(task)
            self._lookup = None
        if self._revision != revision or not self._available(game_id):
            return None
        campaigns = self.campaigns(self.games[game_id])
        candidates = [
            channel for channel in found
            if channel.online and not channel.banned
            and any(campaign.can_earn(channel) and campaign.can_progress_on(channel) for campaign in campaigns)
        ]
        if channel_id is None:
            return candidates
        for channel in candidates:
            if channel.id == channel_id:
                twitch.gui.clear_channel_selection()
                twitch.enter_manual_mode(channel, excluded_game=self.games[game_id])
                twitch._channel_service.record_watch(channel, picked=True)
                twitch.request_games_update()
                return [channel]
        return None

    async def _discover(self, game: Game) -> list[Channel]:
        twitch = self._twitch
        service = twitch._channel_service
        # Use separate objects: browsing must not mutate tracked streams or their topics.
        acl: dict[int, Channel] = {}
        directories: set[bool] = set()
        for campaign in self.campaigns(game):
            if campaign.allowed_channels:
                for channel in campaign.allowed_channels:
                    if channel.id not in acl or not channel._verify_drops:
                        acl[channel.id] = Channel(
                            twitch, id=channel.id, login=channel.login, display_name=channel.name,
                            acl_based=True, verify_drops=channel._verify_drops,
                        )
            else:
                directories.add(not (isinstance(campaign, RewardCampaign) and campaign.sitewide))
        await service.bulk_check_online(acl.values(), reject_partial=True)
        channels = {ch.id: ch for ch in acl.values() if ch.valid_live_candidate()}
        for drops_enabled in sorted(directories):
            for channel in await twitch.get_live_streams(game, drops_enabled=drops_enabled):
                if channel.valid_live_candidate():
                    channels[channel.id] = channel
        active = [
            channel for channel in (twitch.watching_channel.get_with_default(None), twitch._manual_target_channel)
            if channel is not None and channel.id in channels and not channel.banned
        ]
        tracked = [ch for ch in twitch.channels.values() if ch.id in channels]
        found = await service.filter_banned_channels(
            channels.values(), retained_channels=[*tracked, *active],
        )
        if any(channel.banned for channel in active):
            # A new ban is the one preview outcome that invalidates an existing watch.
            twitch.request_games_update()
        return found
