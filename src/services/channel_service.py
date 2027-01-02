"""
Channel service for managing channel discovery, online status checks, and priority sorting.

This service handles all channel-related operations including fetching live streams
from directories, bulk online status verification, and channel priority determination.
"""

from __future__ import annotations

import asyncio
import logging
from collections import abc, defaultdict
from time import time
from typing import TYPE_CHECKING

import aiohttp

from src.api.gql_client import private_gql_discovery
from src.config import GQL_OPERATIONS, MAX_INT, GQLRawQuery
from src.config.operations import FOLLOWED_LIVE_QUERY
from src.config.reward_priority import CrossGameRewards, RewardPriority
from src.exceptions import ExitRequest, GQLException, MinerException
from src.models.channel import Channel
from src.models.reward_campaign import RewardCampaign
from src.services.game_order import TemporaryGameOrder
from src.utils import chunk


if TYPE_CHECKING:
    from src.config import GQLRequest, JsonType
    from src.core.client import Twitch
    from src.models.game import Game
    from src.services.game_order import TemporaryGameOrder


logger = logging.getLogger("TwitchDrops")


class ChannelService:
    """
    Service responsible for channel management operations.

    Handles:
    - Channel priority calculation
    - Live stream discovery from game directories
    - Bulk online status checks for ACL channels
    - Channel sorting by viewers and priority
    """

    # Bound for the whole optional follows lookup, AvailableDrops checks included.
    FOLLOW_LOOKUP_TIMEOUT = 30

    def __init__(self, twitch: Twitch) -> None:
        """
        Initialize the channel service.

        Args:
            twitch: The Twitch client instance
        """
        self._twitch = twitch
        self._banned_channels: dict[int, Channel] = {}
        self._idle_bans: dict[int, Channel] = {}
        self._ban_requests: dict[str, object] = {}
        self._ban_refresh: asyncio.TimerHandle | None = None
        # IDs of live channels the account follows, from the last discovery.
        self._followed_ids: set[int] = set()
        self._follow_generation = 0
        # The channel the user last picked by hand; the follow tie-break never undoes it.
        self.picked_channel_id: int | None = None

    @property
    def banned_channels(self) -> list[Channel]:
        return [channel for channel in self._banned_channels.values() if channel.banned]

    def clear_bans(self) -> None:
        """Release account-owned ban and follow state and the ban expiry callback."""
        if self._ban_refresh is not None:
            self._ban_refresh.cancel()
            self._ban_refresh = None
        self._banned_channels.clear()
        self._idle_bans.clear()
        self._ban_requests.clear()
        self._follow_generation += 1
        self._followed_ids.clear()
        self.picked_channel_id = None

    def _schedule_ban_refresh(self) -> None:
        if self._ban_refresh is not None:
            self._ban_refresh.cancel()
            self._ban_refresh = None
        expiries = [channel.ban_expires_at for channel in self.banned_channels
                    if channel.ban_expires_at is not None]
        if expiries:
            self._ban_refresh = asyncio.get_running_loop().call_later(
                max(0, min(expiries) - time()), self._ban_expired,
            )

    def _ban_expired(self) -> None:
        self._ban_refresh = None
        # Queue discovery through the existing safe state-machine transition.
        self._twitch.request_games_update()
        self._schedule_ban_refresh()

    def get_priority(self, channel: Channel) -> int:
        """
        Return a priority number for a given channel based on games_to_watch order.

        Priority is determined by the position of the channel's game in the
        wanted_games list. Lower numbers indicate higher priority.

        Args:
            channel: The channel to evaluate

        Returns:
            Priority number where:
            - 0 has the highest priority (first in games_to_watch list)
            - Higher numbers indicate lower priority
            - MAX_INT signifies the lowest possible priority (unwanted game or offline)
        """
        if (
            (game := channel.game) is None  # None when OFFLINE or no game set
            or game not in self._twitch.wanted_games  # we don't care about the played game
        ):
            return MAX_INT
        return self._twitch.wanted_games.index(game)

    def get_mining_priority(self, channel: Channel) -> tuple[float, ...]:
        """A temporary dashboard order first, then the default mining priority."""
        key = self._default_mining_priority(channel)
        order = getattr(self._twitch, "game_order", None)
        if not isinstance(order, TemporaryGameOrder) or not order.active:
            return key
        return (self._manual_rank(channel, order), *key)

    def get_selection_priority(self, channel: Channel) -> tuple[tuple[float, ...], bool, int]:
        """Mining priority, then ACL channels, then channels that progress more wanted campaigns.

        In a game with a reward and a regular campaign, a channel without the drops flag
        progresses only the reward campaign, so a drops-enabled channel goes first.
        """
        earnable = [
            campaign for campaign in self._twitch.inventory
            if campaign.game in self._twitch.wanted_games and campaign.can_earn(channel)
        ]
        # Only a reward campaign makes flagless channels watchable, so other games keep
        # their viewer order.
        progressable = (
            sum(campaign.can_progress_on(channel) for campaign in earnable)
            if any(isinstance(campaign, RewardCampaign) for campaign in earnable)
            else 0
        )
        return (self.get_mining_priority(channel), not self._ranks_as_acl(channel), -progressable)

    def _ranks_as_acl(self, channel: Channel) -> bool:
        """A live channel that only a reward names goes first only while it can earn that reward."""
        return channel.acl_based and (not channel._verify_drops or not channel.online or any(
            isinstance(campaign, RewardCampaign) and bool(campaign.allowed_channels)
            and campaign.game in self._twitch.wanted_games and campaign.can_earn(channel)
            for campaign in self._twitch.inventory
        ))

    def prioritize_followed(self, channels: list[Channel]) -> None:
        """Promote follows within matching priority, ACL and eligible-drop groups."""
        if not self._follow_tie_break():
            return
        by_priority: dict[tuple[tuple[float, ...], bool], list[int]] = defaultdict(list)
        for index, channel in enumerate(channels):
            if channel.online and not channel.banned:
                by_priority[(self.get_mining_priority(channel), self._ranks_as_acl(channel))].append(index)
        for indices in by_priority.values():
            if len({channels[index].id in self._followed_ids for index in indices}) < 2:
                continue
            by_drops: dict[frozenset[tuple[str, str]], list[int]] = defaultdict(list)
            for index in indices:
                if drops := self.mineable_drops(channels[index]):
                    by_drops[drops].append(index)
            for matching in by_drops.values():
                ranked = sorted(
                    (channels[index] for index in matching),
                    key=lambda channel: channel.id not in self._followed_ids,
                )
                for index, channel in zip(matching, ranked, strict=True):
                    channels[index] = channel

    def prefer_followed_switch(self, candidate: Channel, current: Channel) -> bool:
        """Break an existing automatic selection tie for the same eligible drops."""
        if (not self._follow_tie_break() or candidate.id not in self._followed_ids
                or current.id in self._followed_ids):
            return False
        drops = self.mineable_drops(candidate)
        return bool(drops) and drops == self.mineable_drops(current)

    def mineable_drops(self, channel: Channel) -> frozenset[tuple[str, str]]:
        """Identify the exact drops a channel offers for ranking and stall recovery."""
        return frozenset(
            (campaign.id, drop.id)
            for campaign in self._twitch.inventory
            if campaign.game in self._twitch.wanted_games
            and campaign.can_progress_on(channel)
            for drop in campaign.mining_targets
            if drop.can_earn(channel)
        )

    def record_watch(self, channel: Channel, *, picked: bool = False) -> None:
        """Remember a hand-picked channel; watching any other channel ends that protection."""
        if picked:
            self.picked_channel_id = channel.id
        elif channel.id != self.picked_channel_id:
            self.picked_channel_id = None

    def _prefer_followed(self) -> bool:
        return getattr(getattr(self._twitch, "settings", None), "prefer_followed_channels", False) is True

    def _follow_tie_break(self) -> bool:
        """Off while a hand-picked channel (manual mode or a same-game click) is watched."""
        if (
            not self._prefer_followed() or not self._followed_ids
            or getattr(self._twitch, "_manual_target_channel", None) is not None
        ):
            return False
        watching = getattr(self._twitch, "watching_channel", None)
        watched = watching.get_with_default(None) if watching is not None else None
        return watched is None or watched.id != self.picked_channel_id

    async def get_followed_live_channels(self, known_ids: abc.Set[int] = frozenset()) -> set[Channel]:
        """Live followed channels with drops enabled on a wanted game, for discovery.

        Directory discovery only returns each game's top live channels, so smaller
        followed channels are looked up here. ``known_ids`` are already tracked and
        are not checked again. Any failure keeps the previous follow set and adds
        nothing; this optional lookup is bounded and never blocks mining.
        """
        if not self._prefer_followed():
            self._followed_ids.clear()
            return set()
        generation = self._follow_generation
        try:
            with private_gql_discovery():
                followed, found = await asyncio.wait_for(
                    self._lookup_followed(known_ids), timeout=self.FOLLOW_LOOKUP_TIMEOUT,
                )
        except ExitRequest:
            raise
        except (MinerException, aiohttp.ClientError, TimeoutError,
                KeyError, TypeError, IndexError, ValueError):
            # Never log response bodies or exception text from account data.
            logger.warning("Followed channels lookup failed; using game directories only")
            return set()
        if not self._prefer_followed():
            self._followed_ids.clear()
            return set()
        if self._follow_generation != generation:
            return set()
        self._followed_ids = followed
        logger.info(f"Followed channels: {len(followed)} live, {len(found)} new with drops")
        return found

    async def _lookup_followed(self, known_ids: abc.Set[int]) -> tuple[set[int], set[Channel]]:
        response = await self._twitch.gql_request(GQLRawQuery(FOLLOWED_LIVE_QUERY))
        if not isinstance(response, dict) or response.get("errors"):
            raise MinerException("No reliable followed channel response")
        edges = response["data"]["currentUser"]["followedLiveUsers"]["edges"]
        if not isinstance(edges, list):
            raise MinerException("Invalid followed channel connection")
        logins = {int(edge["node"]["id"]): edge["node"]["login"] for edge in edges[:100]}
        if any(channel_id <= 0 or not isinstance(login, str) or not login
               for channel_id, login in logins.items()):
            raise MinerException("Invalid followed channel response")
        followed = set(logins)
        candidates = [
            Channel(self._twitch, id=channel_id, login=login, verify_drops=True)
            for channel_id, login in logins.items() if channel_id not in known_ids
        ]
        await self.bulk_check_online(candidates, reject_partial=True)
        wanted = [channel for channel in candidates
                  if channel.online and channel.game in self._twitch.wanted_games]
        await self._confirm_drops(wanted)
        return followed, {channel for channel in wanted if channel.drops_enabled}

    async def verify_reward_channels(self, channels: abc.Iterable[Channel]) -> None:
        """Set the drops flag of live channels that only a reward names, for other campaigns."""
        wanted = [channel for channel in channels
                  if channel._verify_drops and channel.online and channel.game in self._twitch.wanted_games]
        if wanted:
            with private_gql_discovery():
                await asyncio.wait_for(self._confirm_drops(wanted), timeout=self.FOLLOW_LOOKUP_TIMEOUT)

    @staticmethod
    async def _confirm_drops(channels: list[Channel]) -> None:
        """GetStreamInfo cannot tell whether drops are enabled; ask Twitch per live channel."""
        streams = [channel._stream for channel in channels]
        results = await asyncio.gather(
            *(channel.fetch_drops_enabled(channel.game) for channel in channels),
            return_exceptions=True,
        )
        if any(isinstance(result, ExitRequest) for result in results):
            raise ExitRequest()
        for stream, ok in zip(streams, results, strict=True):
            if stream is not None:
                stream.drops_enabled = ok is True

    def _manual_rank(self, channel: Channel, order: TemporaryGameOrder) -> int:
        """Rank only wanted campaigns this channel can currently progress."""
        if not channel.online or channel.banned:
            return order.rank(None)
        wanted = self._twitch.wanted_games
        return min(
            (order.rank(campaign.game.name) for campaign in self._twitch.inventory
             if campaign.game in wanted and campaign.can_earn(channel)
             and campaign.can_progress_on(channel)),
            default=order.rank(None),
        )

    def _default_mining_priority(self, channel: Channel) -> tuple[int, int] | tuple[int, int, float, int]:
        """Selected games first; optional reward type/deadline before game order."""
        priority = self.get_priority(channel)
        settings = getattr(self._twitch, "settings", None)
        policy = RewardPriority(settings)
        fallback = getattr(settings, "priority_list_only", True) is False or CrossGameRewards.active(settings)
        if not fallback and not policy.enabled:
            return (0, priority)
        selected_names = {name.lower() for name in getattr(settings, "games_to_watch", [])}
        candidates = [campaign for campaign in self._twitch.inventory
            if channel.online and not channel.banned
            and campaign.game in self._twitch.wanted_games
            and campaign.can_earn(channel)
            and campaign.can_progress_on(channel)]
        selected = [campaign for campaign in candidates if campaign.game.name.lower() in selected_names]
        tier = 0 if not fallback or selected else 1
        if not policy.enabled:
            return (tier, priority)
        rank, deadline = min((policy.campaign_key(campaign) for campaign in (selected or candidates)),
                             default=(len(policy.TYPES), float("inf")))
        return (tier, rank, deadline, priority)

    def sort_by_viewers(self, channels: abc.Iterable[Channel]) -> list[Channel]:
        """Order channels by viewers: most first, or fewest first with prefer_small_streamers.

        Offline channels (no viewer count) stay last either way.
        """
        settings = getattr(self._twitch, "settings", None)
        if getattr(settings, "prefer_small_streamers", False) is not True:
            return sorted(channels, key=self.get_viewers_key, reverse=True)
        return sorted(channels, key=self._fewest_viewers_key)

    def order_for_selection(self, channels: abc.Iterable[Channel]) -> list[Channel]:
        """Rank discovered or tracked channels without replacing a watchable pick."""
        ordered = self.sort_by_viewers(channels)
        ordered.sort(key=self.get_selection_priority)
        self.prioritize_followed(ordered)
        return ordered

    @classmethod
    def _fewest_viewers_key(cls, channel: Channel) -> tuple[bool, int]:
        viewers = cls.get_viewers_key(channel)
        return (viewers < 0, viewers)

    @staticmethod
    def get_viewers_key(channel: Channel) -> int:
        """
        Sort key for channels by viewer count (descending).

        Args:
            channel: The channel to evaluate

        Returns:
            Viewer count, or -1 if not available (offline channels)
        """
        if (viewers := channel.viewers) is not None:
            return viewers
        return -1

    async def get_live_streams(
        self, game: Game, *, limit: int = 20, drops_enabled: bool = True
    ) -> list[Channel]:
        """
        Fetch live streams for a specific game from Twitch directory.

        Args:
            game: The game to fetch streams for
            limit: Maximum number of streams to return (default: 20)
            drops_enabled: Only return channels with drops enabled (default: True)

        Returns:
            List of Channel objects representing live streams

        Raises:
            MinerException: If the GQL request fails
        """
        filters: list[str] = []
        if drops_enabled:
            filters.append("DROPS_ENABLED")

        try:
            response = await self._twitch.gql_request(
                GQL_OPERATIONS["GameDirectory"].with_variables(
                    {
                        "limit": limit,
                        "slug": game.slug,
                        "options": {
                            "includeRestricted": ["SUB_ONLY_LIVE"],
                            "systemFilters": filters,
                        },
                    }
                )
            )
        except GQLException as exc:
            raise MinerException(f"Game: {game.slug}") from exc

        game_data = response["data"].get("game")
        if game_data is None:
            return []
        return [
            Channel.from_directory(
                self._twitch, stream_channel_data["node"], drops_enabled=drops_enabled
            )
            for stream_channel_data in game_data["streams"]["edges"]
            if stream_channel_data["node"]["broadcaster"] is not None
        ]

    def _sync_bans(self, by_id: dict[str, list[Channel]], replies: dict[str, list[JsonType]]) -> None:
        """Apply optional replies by ID and sync only matching objects from either list."""
        for key, instances in by_id.items():
            channel_id = instances[0].id
            for cache in (self._banned_channels, self._idle_bans):
                if channel_id in cache:
                    instances.append(cache[channel_id])
            # An optional read can fail after the other list confirmed a ban.
            if known := next((ch for ch in instances if ch.banned), None):
                for channel in instances:
                    channel.inherit_ban(known)
            matching = replies.get(key, [])
            for row in matching:
                # Ambiguous duplicates may confirm a ban but must never lift one.
                if len(matching) > 1 and instances[0].banned:
                    break
                for channel in instances:
                    channel.update_ban_status(row)
            if not instances[0].banned:
                self._idle_bans.pop(channel_id, None)

    async def update_idle_bans(self, channels: abc.Sequence[Channel]) -> None:
        """Do not add idle-only channels to discovery, topic limits or its expiry timer."""
        by_id: dict[str, list[Channel]] = defaultdict(list)
        for channel in channels:
            by_id[str(channel.id)].append(channel)
        replies = await self._ban_replies(by_id)
        # A tracked channel can go online and be selected before the next discovery.
        # Include retained objects even if a reload already removed them from channels.
        twitch = self._twitch
        retained: dict[int, Channel] = {}
        for current in (
            *twitch.channels.values(), twitch._manual_target_channel,
            twitch.watching_channel.get_with_default(None),
        ):
            if current is not None and str(current.id) in by_id:
                by_id[str(current.id)].append(current)
                retained.setdefault(current.id, current)
        self._sync_bans(by_id, replies)
        self._idle_bans.update((ch.id, ch) for ch in channels if ch.banned)
        self._banned_channels.update((ch.id, ch) for ch in retained.values() if ch.banned)
        if any(ch.id in self._banned_channels for ch in channels):
            self._schedule_ban_refresh()

    async def filter_banned_channels(
        self, channels: abc.Iterable[Channel], *, retained_channels: abc.Iterable[Channel] = (),
    ) -> list[Channel]:
        """Filter discovery candidates and synchronize retained same-account objects."""
        channel_list = list(channels)
        by_id: dict[str, list[Channel]] = {}
        for channel in (*channel_list, *retained_channels, *self.banned_channels):
            by_id.setdefault(str(channel.id), []).append(channel)
        if not by_id:
            return []
        self._sync_bans(by_id, await self._ban_replies(by_id))
        self._banned_channels = {
            instances[0].id: instances[0] for instances in by_id.values() if instances[0].banned
        }
        self._schedule_ban_refresh()
        return [channel for channel in channel_list if not channel.banned]

    async def _ban_replies(self, by_id: dict[str, list[Channel]]) -> dict[str, list[JsonType]]:
        """Ignore stale replies for overlapping IDs without dropping the rest of a batch."""
        unique_channels = [instances[0] for instances in by_id.values()]
        replies: dict[str, list[JsonType]] = defaultdict(list)
        request = object()
        self._ban_requests.update((key, request) for key in by_id)
        tasks = [
            asyncio.create_task(asyncio.wait_for(
                self._twitch.gql_request([channel.ban_gql for channel in batch]), timeout=10,
            ))
            for batch in chunk(unique_channels, 20)
        ]
        try:
            for task in asyncio.as_completed(tasks):
                try:
                    response = await task
                except ExitRequest:
                    raise
                except (MinerException, aiohttp.ClientError, TimeoutError,
                        AttributeError, KeyError, TypeError, IndexError, ValueError):
                    # GQL/JSON normalization can fail before malformed optional
                    # responses reach us. Never expose their bodies or exceptions.
                    continue
                for row in response if isinstance(response, list) else [response]:
                    data = row.get("data") if isinstance(row, dict) else None
                    user = data.get("user") if isinstance(data, dict) else None
                    if isinstance(user, dict) and isinstance(user.get("id"), str):
                        replies[user["id"]].append(row)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for key in by_id:
                if self._ban_requests.get(key) is request:
                    del self._ban_requests[key]
                else:
                    replies.pop(key, None)
        return replies

    async def refresh_watched_channel(self, channels: set[Channel]) -> None:
        """
        Recheck the watched channel during discovery and keep tracking it while online.

        Directories list only each game's top channels and cleanup drops websocket
        topics, so an omitted channel would otherwise never hear about its stream ending.
        A failed check keeps the known state; the watch loop and next reload retry it.

        Args:
            channels: The discovered channels, updated with newer watched-stream status
        """
        watching = self._twitch.watching_channel.get_with_default(None)
        if watching is None:
            return
        previous = watching._stream
        fresh = await watching.refresh_stream()
        discovered = next((channel for channel in channels if channel == watching), None)
        if discovered is not None and discovered is not watching:
            watching.cancel_online_check()
            if fresh:
                if (
                    discovered.acl_based and discovered._verify_drops and not watching._verify_drops
                    and watching._stream is not None
                    and (previous is None or previous != watching._stream or previous.game != watching.game)
                ):
                    # The old directory result cannot qualify a different game or broadcast.
                    # CHANNEL_SWITCH still checks this object until the new one is eligible.
                    watching._stream.drops_enabled = False
                discovered.sync_stream_from(watching)
        elif watching.online:
            channels.add(watching)
        if fresh and not watching.online:
            if discovered is not None and not discovered.acl_based:
                channels.discard(discovered)
            manual = self._twitch._manual_target_channel
            if (
                manual is not None and manual.id == watching.id
                and manual is not watching and manual is not discovered
            ):
                manual.sync_stream_from(watching)

    async def bulk_check_online(
        self, channels: abc.Iterable[Channel], *, reject_partial: bool = False,
    ) -> None:
        """
        Utilize batch GQL requests to check ONLINE status for multiple channels at once.

        This method efficiently checks the online status and drops_enabled flag
        for a large number of channels by batching GraphQL requests.

        Args:
            channels: Iterable of Channel objects to check
        """
        channel_list = list(channels)
        acl_streams_map: dict[int, JsonType] = {}
        stream_gql_ops: list[GQLRequest] = [channel.stream_gql for channel in channel_list]

        if not stream_gql_ops:
            # shortcut for nothing to process
            # NOTE: Have to do this here, because "channels" can be any iterable
            return

        # gql_request may return either a single JsonType or a list[JsonType],
        # so accept the union in the Task type.
        stream_gql_tasks: list[asyncio.Task[JsonType | list[JsonType]]] = [
            asyncio.create_task(self._twitch.gql_request(stream_gql_chunk))
            for stream_gql_chunk in chunk(stream_gql_ops, 20)
        ]

        try:
            for coro in asyncio.as_completed(stream_gql_tasks):
                response = await coro
                # Normalize response to a list for uniform processing
                if isinstance(response, list):
                    response_list: list[JsonType] = response
                else:
                    response_list = [response]
                for response_json in response_list:
                    if reject_partial and (
                        not isinstance(response_json, dict) or response_json.get("errors")
                    ):
                        raise MinerException("No reliable followed channel stream response")
                    channel_data: JsonType = response_json["data"]["user"]
                    if channel_data is not None:
                        acl_streams_map[int(channel_data["id"])] = channel_data
        finally:
            for task in stream_gql_tasks:
                task.cancel()
            await asyncio.gather(*stream_gql_tasks, return_exceptions=True)

        # Update all channels with their stream data
        for channel in channel_list:
            channel_id = channel.id
            if channel_id not in acl_streams_map:
                continue
            channel_data = acl_streams_map[channel_id]
            if channel_data["stream"] is None:
                continue
            # Update channel with stream data (no available drops check)
            channel.external_update(channel_data, [])
