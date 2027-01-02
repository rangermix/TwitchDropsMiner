"""
Inventory service for managing campaigns, drops, and inventory fetching.

This service handles fetching campaign data from Twitch's GraphQL API,
managing the inventory state, and determining active campaigns.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, Any, TypeVar

import aiohttp
from dateutil.parser import isoparse

from src.api import GQLClient
from src.api.gql_client import private_gql_discovery
from src.auth.session_bundle import SessionError
from src.config import GQL_OPERATIONS, State
from src.config.constants import GQLRawQuery
from src.config.operations import (
    REWARD_ARTWORK_QUERY,
    REWARD_CAMPAIGNS_QUERY,
    REWARD_CHANNELS_QUERY,
    REWARD_COMPLETED_QUERY,
    REWARD_HINTS_QUERY,
    REWARD_PROGRESS_QUERY,
)
from src.config.reward_priority import CrossGameRewards, RewardPriority
from src.exceptions import (
    ExitRequest,
    GQLException,
    LoginException,
    MinerException,
    RequestException,
)
from src.i18n import _
from src.models import DropsCampaign, RewardCampaign
from src.models.reward_campaign import RewardLedger
from src.services.game_order import TemporaryGameOrder
from src.services.manual_channels import ManualChannels
from src.utils import chunk


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from src.config import JsonType
    from src.core.client import Twitch
    from src.models.channel import Channel


logger = logging.getLogger("TwitchDrops")
_T = TypeVar("_T")


def _as_list(value: object) -> list[Any]:
    """Treat anything that is not a list as empty, so a malformed entry is skipped."""
    return value if isinstance(value, list) else []


def _has_id(entry: object) -> bool:
    """Whether the entry is a dict with a non-empty string ID."""
    return isinstance(entry, dict) and isinstance(entry.get("id"), str) and bool(entry["id"])


REWARD_LOAD_TIMEOUT = 15
REWARD_OPTIONAL_TIMEOUT = 5
# Leave time for cleanup and campaign construction before the overall deadline.
ARTWORK_START_LIMIT = REWARD_LOAD_TIMEOUT - REWARD_OPTIONAL_TIMEOUT - 1


# Delay before retrying an inventory fetch that Twitch rejected.
INVENTORY_RETRY_DELAY = timedelta(minutes=2)

# Failures a malformed or slow reward reply can raise; none may block regular drops.
REWARD_ERRORS = (MinerException, aiohttp.ClientError, KeyError, IndexError, TypeError,
                 ValueError, AttributeError, TimeoutError)


class InventoryService:
    """
    Service responsible for inventory and campaign management.

    Handles:
    - Fetching campaign details from GraphQL
    - Fetching inventory (in-progress campaigns)
    - Determining active campaign for a channel
    - Managing campaign data and claimed benefits
    """

    def __init__(self, twitch: Twitch) -> None:
        """
        Initialize the inventory service.

        Args:
            twitch: The Twitch client instance
        """
        self._twitch = twitch
        # Consecutive failed inventory fetches; sets the retry backoff.
        self._failed_fetches = 0
        # Reward grants, claims and stale readings per group; outlives reloads and failed ones.
        self._reward_ledger = RewardLedger()
        # Twitch users of the channels that reward campaigns name, by login.
        self._reward_channels: dict[str, JsonType] = {}

    def _clear_inventory_state(self) -> None:
        """Clear derived campaign and drop state before replacing inventory."""
        self._twitch._drops.clear()
        self._twitch._campaigns.clear()
        self._twitch.gui.inv.clear()
        self._twitch.inventory.clear()
        self._twitch._mnt_triggers.clear()

    def clear_cached_state(self) -> None:
        """Clear local derived miner state while preserving credentials and settings."""
        logger.info("Clearing local derived campaign and channel state")
        self._failed_fetches = 0
        self._reward_channels.clear()
        self._twitch._inventory_loaded = False

        self._twitch.stop_watching()
        self._twitch.restart_watching()

        tracked_channels = list(self._twitch.channels.values())
        self._twitch._remove_channel_topics(tracked_channels)
        self._twitch.channels.clear()
        self._twitch.gui.channels.clear()
        self._twitch.gui.clear_channel_selection()

        had_choices = bool(self._twitch.manual_channels.games)
        self._twitch.manual_channels.games.clear()
        if not self._twitch.clear_manual_mode("Local cache cleared") and had_choices:
            self._twitch.gui.broadcast_manual_mode_change(self._twitch.get_manual_mode_info())
        self._twitch.wanted_games.clear()
        self._clear_inventory_state()
        self._twitch.gui.set_games(set())
        self._twitch.gui.broadcast_wanted_items()

        # In place, campaigns share the ledger. A replaced account or Clear All Cache must not
        # inherit another account's grants, stale readings or holds; a load reseeds announced.
        for part in (
            self._reward_ledger.announced, self._reward_ledger.stale, self._reward_ledger.uncredited,
            self._reward_ledger.pending_history, self._reward_ledger.pending_alerts,
            self._reward_ledger.claim_attempts,
        ):
            part.clear()

        if self._twitch._mnt_task is not None and not self._twitch._mnt_task.done():
            self._twitch._mnt_task.cancel()
        self._twitch._mnt_task = None

    async def fetch_campaigns(
        self, campaigns_chunk: list[tuple[str, JsonType]]
    ) -> dict[str, JsonType]:
        """
        Fetch detailed campaign data for a chunk of campaign IDs.

        Args:
            campaigns_chunk: List of (campaign_id, campaign_data) tuples

        Returns:
            Dictionary mapping campaign IDs to their detailed data
        """
        campaign_ids: dict[str, JsonType] = dict(campaigns_chunk)
        auth_state = await self._twitch.get_auth()

        response_list_raw = await self._twitch.gql_request(
            [
                GQL_OPERATIONS["CampaignDetails"].with_variables(
                    {"channelLogin": str(auth_state.user_id), "dropID": cid}
                )
                for cid in campaign_ids
            ]
        )

        # Ensure we have a list
        response_list: list[JsonType] = (
            response_list_raw if isinstance(response_list_raw, list) else [response_list_raw]
        )

        fetched_data: dict[str, JsonType] = {}
        for response_json in response_list:
            # A summary lacks eligibility and drops. Never substitute it for a failed read.
            data = self._response_data(response_json)
            user = data.get("user")
            details = user.get("dropCampaign") if isinstance(user, dict) else None
            if not isinstance(details, dict) or not _has_id(details):
                raise GQLException("Missing campaign details")
            fetched_data[details["id"]] = details
        if fetched_data.keys() != campaign_ids.keys():
            raise GQLException("Incomplete campaign details")
        return GQLClient.merge_data(campaign_ids, fetched_data)

    @staticmethod
    def _parse_reward_progress(response: JsonType) -> tuple[dict[str, JsonType], dict[str, str]]:
        """Return reward group readings and the in-progress campaign ID, both keyed by group ID."""
        in_progress = response["data"]["currentUser"]["inventory"][
            "viewerRewardDropCampaignsInProgress"
        ]
        readings: dict[str, JsonType] = {}
        campaign_ids: dict[str, str] = {}
        for campaign in _as_list(in_progress):
            if not isinstance(campaign, dict):
                continue
            for group in _as_list(campaign.get("rewardGroups")):
                if _has_id(group) and isinstance(group.get("self"), dict):
                    readings[group["id"]] = group["self"]
                    if isinstance(campaign.get("id"), str):
                        campaign_ids[group["id"]] = campaign["id"]
        return readings, campaign_ids

    async def _fetch_reward_progress(self) -> tuple[dict[str, JsonType], dict[str, str]]:
        """Query the viewer's reward group progress (see _parse_reward_progress)."""
        with private_gql_discovery():
            response = await self._twitch.gql_request(GQLRawQuery(REWARD_PROGRESS_QUERY))
        return self._parse_reward_progress(response)

    @staticmethod
    def _parse_reward_hints(response: JsonType) -> tuple[dict[str, str], set[str]]:
        """Return window end times by group ID and the IDs of rewards Twitch reports as badges.

        The two hints are read independently, so a missing one never drops the other.
        """
        windows: dict[str, str] = {}
        badges: set[str] = set()
        in_progress = response["data"]["currentUser"]["inventory"][
            "viewerRewardDropCampaignsInProgress"
        ]
        for campaign in _as_list(in_progress):
            if not isinstance(campaign, dict):
                continue
            for group in _as_list(campaign.get("rewardGroups")):
                if not isinstance(group, dict):
                    continue
                reading = group.get("self")
                window = reading.get("currentWindow") if isinstance(reading, dict) else None
                if _has_id(group) and isinstance(window, dict) and window.get("expiresAt") is not None:
                    windows[group["id"]] = window["expiresAt"]
                for reward in _as_list(group.get("rewards")):
                    if not _has_id(reward):
                        continue
                    detail = reward.get("dropDetail")
                    if isinstance(detail, dict) and isinstance(detail.get("badge"), dict):
                        badges.add(reward["id"])
        return windows, badges

    async def _optional_reward_query(
        self, query: str, parse: Callable[[JsonType], _T], empty: _T, unavailable: str,
        variables: JsonType | None = None,
    ) -> _T:
        """Run an optional reward query; any failure only loses its result (logged at info)."""
        try:
            response = await asyncio.wait_for(
                self._twitch.gql_request(GQLRawQuery(query, variables)), timeout=REWARD_OPTIONAL_TIMEOUT
            )
            return parse(response)
        except ExitRequest:
            raise
        except REWARD_ERRORS:
            logger.info(unavailable)
            return empty

    async def _fetch_reward_hints(self) -> tuple[dict[str, str], set[str]]:
        """Return (window end times, badge reward IDs); any failure only loses these hints."""
        return await self._optional_reward_query(
            REWARD_HINTS_QUERY, self._parse_reward_hints, ({}, set()),
            "Reward hints are unavailable; a granted goal is treated as done",
        )

    @staticmethod
    def _parse_completed_reward_campaigns(response: JsonType) -> set[str]:
        """Return the IDs of reward campaigns Twitch lists with status COMPLETED."""
        completed = response["data"]["currentUser"]["inventory"]["completedRewardCampaigns"]
        return {
            entry["id"]
            for entry in _as_list(completed)
            if _has_id(entry) and entry.get("status") == "COMPLETED"
        }

    async def _fetch_completed_reward_campaigns(self) -> set[str]:
        """Return completed reward campaign IDs; any failure only loses this list."""
        return await self._optional_reward_query(
            REWARD_COMPLETED_QUERY, self._parse_completed_reward_campaigns, set(),
            "Completed Open Reward Campaigns are unavailable; none are skipped",
        )

    async def fetch_reward_campaigns(self) -> list[RewardCampaign]:
        """Build watch-based Open Reward Campaigns; failures never block regular drops."""
        try:
            # The GQL client retries some service errors without a cap, so bound the whole call.
            with private_gql_discovery():
                return await asyncio.wait_for(self._load_reward_campaigns(), timeout=REWARD_LOAD_TIMEOUT)
        except ExitRequest:
            raise
        except REWARD_ERRORS:
            logger.warning("Open Reward Campaigns could not be loaded; regular drops are unaffected")
            return []

    @staticmethod
    def _reward_entries(
        campaigns: object,
    ) -> Iterator[tuple[tuple[str, str, str], JsonType, JsonType]]:
        """Join optional artwork by IDs, never by list order or reward name."""
        for campaign in _as_list(campaigns):
            if not _has_id(campaign):
                continue
            for group in _as_list(campaign.get("rewardGroups")):
                if not _has_id(group):
                    continue
                for reward in _as_list(group.get("rewards")):
                    if _has_id(reward):
                        yield (campaign["id"], group["id"], reward["id"]), campaign, reward

    async def _load_reward_artwork(self, catalog: object, started: float) -> None:
        missing = {
            key: (campaign, reward)
            for key, campaign, reward in self._reward_entries(catalog)
            if not RewardCampaign.reward_image(reward, campaign)
            and (campaign.get("isSitewide") is True or RewardCampaign.watch_groups(campaign))
        }
        # Slow essential reads take precedence over a cosmetic request.
        if not missing or monotonic() - started >= ARTWORK_START_LIMIT:
            return
        artwork: list[JsonType] = await self._optional_reward_query(
            REWARD_ARTWORK_QUERY, lambda reply: reply["data"]["rewardCampaignsAvailableToUser"],
            [], "Optional reward artwork is unavailable",
        )
        for key, source, item in self._reward_entries(artwork):
            if key in missing:
                campaign, reward = missing[key]
                campaign["image"] = source.get("image")
                reward["bannerImage"] = item.get("bannerImage")

    async def _load_reward_channels(self, catalog: object) -> None:
        """Look up the channels that game-specific campaigns name and that are not known yet."""
        logins = {
            login
            for data in _as_list(catalog)
            if isinstance(data, dict) and data.get("isSitewide") is False
            and RewardCampaign.watch_groups(data)
            for login in RewardCampaign.named_channels(data.get("summary"))
        } - self._reward_channels.keys()
        if not logins:
            return
        users: list[JsonType] = await self._optional_reward_query(
            REWARD_CHANNELS_QUERY, lambda reply: _as_list(reply["data"]["users"]), [],
            "Reward campaign channels are unavailable; campaigns for one channel are skipped",
            {"logins": sorted(logins)},
        )
        for user in users:
            if _has_id(user) and user["id"].isdecimal():
                login = user.get("login")
                if isinstance(login, str) and login in logins:
                    self._reward_channels[login] = user

    async def _load_reward_campaigns(self) -> list[RewardCampaign]:
        started = monotonic()
        progress_response, response = await self._twitch.gql_request(
            [GQLRawQuery(REWARD_PROGRESS_QUERY), GQLRawQuery(REWARD_CAMPAIGNS_QUERY)]
        )
        progress, campaign_ids = self._parse_reward_progress(progress_response)
        catalog = response["data"]["rewardCampaignsAvailableToUser"] or []
        # Bound optional queries concurrently and drain all siblings on failure or exit.
        tasks = (
            asyncio.create_task(self._fetch_reward_hints()),
            asyncio.create_task(self._fetch_completed_reward_campaigns()),
            asyncio.create_task(self._load_reward_artwork(catalog, started)),
            asyncio.create_task(self._load_reward_channels(catalog)),
        )
        try:
            (windows, badges), completed, *_ = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        logger.debug(
            "Reward inventory: %d group readings, %d windows, %d badges, %d completed campaigns",
            len(progress), len(windows), len(badges), len(completed),
        )
        user_id = (await self._twitch.get_auth()).user_id
        campaigns: list[RewardCampaign] = []
        build_campaign = partial(
            RewardCampaign.from_reward_campaign, self._twitch, progress_by_group=progress,
            user_id=user_id, windows=windows, campaign_ids=campaign_ids,
            badge_rewards=badges, ledger=self._reward_ledger, channels=self._reward_channels,
        )
        # shortcut: Twitch does not say whether a game-specific campaign needs an account link. One
        # that does gets no credit and is held; add a check when the list reports links.
        for data in catalog:
            if not isinstance(data, dict):
                continue
            try:
                campaign = build_campaign(data)
                if campaign is None:
                    continue
                # A newly finished group can lose selection to another lane on the same load.
                # Keep its real grant count and reward metadata before discarding that lane.
                for group in data["rewardGroups"]:
                    if not _has_id(group):
                        continue
                    gid = group["id"]
                    if gid in campaign.timed_drops or gid not in self._reward_ledger.announced:
                        continue
                    reading = progress.get(gid)
                    if reading and reading.get("grantCount") != self._reward_ledger.announced[gid]:
                        previous = build_campaign({**data, "rewardGroups": [group]})
                        if previous is not None:
                            previous.queue_new_grants()
                if data["id"] in completed and not campaign.earnable_from_reading:
                    # Built, then dropped: Twitch lists it as completed and no reading says otherwise.
                    campaign.queue_new_grants()
                    logger.debug("Open Reward Campaign %s is completed", campaign.name)
                    continue
                campaigns.append(campaign)
            # Deliberately not REWARD_ERRORS: only a malformed campaign is skipped here; network
            # errors, timeouts and exit requests belong to the caller.
            except (KeyError, TypeError, ValueError, AttributeError):
                logger.warning("Skipping a broken Open Reward Campaign")
        return campaigns

    async def refresh_reward_progress(
        self,
        campaigns: list[RewardCampaign],
        channel: Channel,
        is_current: Callable[[], bool] | None = None,
    ) -> bool:
        """Poll reward progress once for these campaigns; False means the caller should fall back.

        is_current is checked after the request: a reply for a channel that is no longer
        the watched one is dropped without applying (and without a fallback).
        """
        revisions = {campaign.id: campaign.progress_revision for campaign in campaigns}
        try:
            progress, _campaign_ids = await asyncio.wait_for(
                self._fetch_reward_progress(), timeout=5
            )
            for campaign in campaigns:
                # Announcing a previous campaign's grants may have yielded during a switch.
                if is_current is not None and not is_current():
                    return True
                if (
                    self._twitch._campaigns.get(campaign.id) is not campaign
                    or campaign.progress_revision != revisions[campaign.id]
                ):
                    # A newer observation or inventory replacement superseded this reply.
                    continue
                try:
                    drop_id = next(iter(campaign.timed_drops))
                    campaign.apply_reward_progress(progress.get(drop_id), channel)
                    await campaign.announce_new_grants()
                except ExitRequest:
                    raise
                except REWARD_ERRORS:
                    # Only this campaign is unobserved: estimate it, and leave the ones
                    # already applied alone.
                    logger.warning("Reward progress for %s could not be applied", campaign.name)
                    campaign.bump_minutes(channel)
        except ExitRequest:
            raise
        except REWARD_ERRORS:
            return False
        return True

    async def fetch_inventory(self) -> None:
        """
        Fetch the complete inventory including campaigns and drops.

        This method:
        1. Fetches in-progress campaigns (inventory)
        2. Fetches available campaigns
        3. Fetches detailed data for each campaign
        4. Creates DropsCampaign objects
        5. Updates GUI with campaign information
        6. Sets up maintenance triggers for campaign timing changes
        """
        status_update = self._twitch.gui.status.update
        status_update(_.t["gui"]["status"]["fetching_inventory"])
        inventory_fetch_started_at = monotonic()
        try:
            campaigns = await self._read_campaigns()
        except (RequestException, aiohttp.ClientError, TimeoutError) as exc:
            if isinstance(exc, LoginException) and not (
                isinstance(exc, SessionError) and exc.code in ("REQUEST", "RESPONSE")
            ):
                raise
            # Retry soon through the maintenance task, backing off while failures continue.
            self._failed_fetches += 1
            interval = timedelta(minutes=self._twitch.settings.minimum_refresh_interval_minutes)
            delay = INVENTORY_RETRY_DELAY * 2 ** min(self._failed_fetches - 1, 10)
            self._restart_maintenance(retry_after=min(delay, interval))
            raise GQLException("Inventory read failed") from exc
        self._failed_fetches = 0
        await self._publish_inventory(campaigns, inventory_fetch_started_at)

    def _restart_maintenance(self, *, retry_after: timedelta | None = None) -> None:
        """(Re)start the maintenance task, which requests the next inventory reload."""
        if self._twitch._mnt_task is not None and not self._twitch._mnt_task.done():
            self._twitch._mnt_task.cancel()
        self._twitch._mnt_task = asyncio.create_task(
            self._twitch._maintenance_service.run_maintenance_task(retry_after)
        )

    @staticmethod
    def _response_data(response: JsonType) -> JsonType:
        if not isinstance(response, dict) or response.get("errors") or not isinstance(response.get("data"), dict):
            raise GQLException("Missing inventory response data")
        return response["data"]

    @classmethod
    def _current_user(cls, response: JsonType, operation: str) -> JsonType:
        current_user = cls._response_data(response).get("currentUser")
        if not isinstance(current_user, dict):
            raise GQLException(f"{operation} returned no currentUser")
        return current_user

    async def _read_campaigns(self) -> list[DropsCampaign]:
        """Build the required snapshot before touching current inventory or selection."""
        # fetch in-progress campaigns (inventory)
        response = await self._twitch.gql_request(GQL_OPERATIONS["Inventory"])
        inventory = self._current_user(response, "Inventory").get("inventory")
        # A "server error" can also null just the inventory or its claimed benefits.
        if not isinstance(inventory, dict) or not isinstance(inventory.get("gameEventDrops"), list):
            raise GQLException("Inventory returned no inventory data")
        ongoing = inventory.get("dropCampaignsInProgress", ())
        if ongoing is not None and not isinstance(ongoing, list):
            raise GQLException("Invalid in-progress campaign list")
        ongoing_campaigns: list[JsonType] = ongoing or []
        if not all(_has_id(row) for row in ongoing_campaigns):
            raise GQLException("Invalid in-progress campaign")

        # this contains claimed benefit edge IDs, not drop IDs
        try:
            claimed_benefits: dict[str, datetime] = {
                b["id"]: isoparse(b["lastAwardedAt"]) for b in inventory["gameEventDrops"]
            }
        except (KeyError, TypeError, ValueError, OverflowError):
            raise GQLException("Invalid inventory benefit") from None

        inventory_data: dict[str, JsonType] = {c["id"]: c for c in ongoing_campaigns}

        # fetch general available campaigns data (campaigns)
        response = await self._twitch.gql_request(GQL_OPERATIONS["Campaigns"])
        available_list = self._current_user(response, "Campaigns").get("dropCampaigns")
        if not isinstance(available_list, list) or not all(
            _has_id(row) and isinstance(row.get("status"), str) for row in available_list
        ):
            raise GQLException("Invalid available campaign list")
        applicable_statuses = ("ACTIVE", "UPCOMING")
        available_campaigns: dict[str, JsonType] = {
            c["id"]: c
            for c in available_list
            if c["status"] in applicable_statuses  # that are currently not expired
        }

        # fetch detailed data for each campaign, in chunks
        self._twitch.gui.status.update(_.t["gui"]["status"]["fetching_campaigns"])
        fetch_campaigns_tasks: list[asyncio.Task[Any]] = [
            asyncio.create_task(self.fetch_campaigns(campaigns_chunk))
            for campaigns_chunk in chunk(available_campaigns.items(), 20)
        ]

        try:
            for coro in asyncio.as_completed(fetch_campaigns_tasks):
                chunk_campaigns_data = await coro
                inventory_data = GQLClient.merge_data(inventory_data, chunk_campaigns_data)
        finally:
            # as_completed does not own children, including on parent cancellation.
            for task in fetch_campaigns_tasks:
                task.cancel()
            await asyncio.gather(*fetch_campaigns_tasks, return_exceptions=True)

        # A missing game value is valid for retired campaigns. Missing fields
        # inside an otherwise present campaign must not replace a good snapshot.
        try:
            return [
                DropsCampaign(self._twitch, data, claimed_benefits)
                for data in inventory_data.values() if data["game"] is not None
            ]
        except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError):
            raise GQLException("Invalid campaign data") from None

    async def _publish_inventory(
        self, campaigns: list[DropsCampaign], inventory_fetch_started_at: float
    ) -> None:
        status_update = self._twitch.gui.status.update
        campaigns.extend(await self.fetch_reward_campaigns())
        for campaign in campaigns:
            for drop in campaign.drops:
                drop.reconcile_claim(inventory_fetch_started_at)
                if (previous := self._twitch._drops.get(drop.id)) is not None:
                    drop.retain_deferred_claim(previous, inventory_fetch_started_at)
                    # Reward groups keep their own hold (RewardLedger.uncredited).
                    if not isinstance(campaign, RewardCampaign):
                        drop.retain_uncredited_hold(previous)
        campaigns.sort(key=lambda c: c.active, reverse=True)
        campaigns.sort(key=lambda c: c.upcoming and c.starts_at or c.ends_at)
        campaigns.sort(key=lambda c: c.eligible, reverse=True)

        self._clear_inventory_state()
        switch_triggers: set[datetime] = set()

        # add the campaigns to the internal inventory
        for campaign in campaigns:
            drops = {drop.id: drop for drop in campaign.drops}
            self._twitch._drops.update(drops)
            self._twitch.inventory.append(campaign)
            self._twitch._campaigns[campaign.id] = campaign
            if drops:
                switch_triggers.update(campaign.time_triggers)

        status_update(
            _.t["gui"]["status"]["adding_campaigns"].format(counter=f"(0/{len(campaigns)})")
        )
        # Browsers rebuild the whole inventory grid for every inventory event, so send one.
        self._twitch.gui.inv.start_batch()
        add_campaign_tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(self._twitch.gui.inv.add_campaign(campaign))
            for campaign in campaigns
        ]

        try:
            for i, coro in enumerate(asyncio.as_completed(add_campaign_tasks), start=1):
                await coro
                status_update(
                    _.t["gui"]["status"]["adding_campaigns"].format(
                        counter=f"({i}/{len(campaigns)})"
                    )
                )
                if self._twitch._state == State.EXIT:
                    raise ExitRequest()
            # Completed adds may not suspend. Deliver pending cancellation inside
            # this try and let even an empty reload queue its clear before the batch.
            await asyncio.sleep(0)
        finally:
            for task in add_campaign_tasks:
                task.cancel()
            await asyncio.gather(*add_campaign_tasks, return_exceptions=True)
            # Also after an error or exit: the dashboard keeps what was added.
            await self._twitch.gui.inv.finalize_batch()
        # Closing can begin while that event is being sent.
        if self._twitch._state == State.EXIT:
            raise ExitRequest()

        self._twitch._mnt_triggers.extend(sorted(switch_triggers))

        # trim out all triggers that we're already past
        now = datetime.now(UTC)
        while self._twitch._mnt_triggers and self._twitch._mnt_triggers[0] <= now:
            self._twitch._mnt_triggers.popleft()

        # NOTE: maintenance task is restarted at the end of each inventory fetch
        self._restart_maintenance()

        # Announced only now, so the GUI and notification awaits cannot interleave with the rebuild.
        for campaign in campaigns:
            if isinstance(campaign, RewardCampaign):
                campaign.queue_new_grants()
        await self._reward_ledger.announce_pending()

    def get_active_campaign(
        self, channel: Channel | None = None, *, exclude_rewards: bool = False
    ) -> DropsCampaign | None:
        """
        Determine the active campaign for a given channel (or watching channel).

        Returns the campaign with the least remaining minutes that can be earned
        on the specified channel. This is used to determine which drop is actively
        being progressed.

        Args:
            channel: The channel to check (defaults to watching channel)
            exclude_rewards: Skip Open Reward Campaigns, whose progress is polled separately

        Returns:
            The active DropsCampaign, or None if no campaign can be earned
        """
        watching_channel = self._twitch.watching_channel.get_with_default(channel)
        if watching_channel is None:
            # if we aren't watching anything, we can't earn any drops
            return None

        wanted_games, inventory = ManualChannels.watch_inventory(self._twitch, watching_channel)
        campaigns: list[DropsCampaign] = []
        for campaign in inventory:
            if (
                campaign.game in wanted_games
                and campaign.can_earn(watching_channel)
                and campaign.can_progress_on(watching_channel)
                and not (exclude_rewards and isinstance(campaign, RewardCampaign))
            ):
                campaigns.append(campaign)

        if campaigns:
            campaigns.sort(key=lambda c: c.remaining_minutes)
            policy = RewardPriority(self._twitch.settings)
            if policy.enabled:
                selected = {name.lower() for name in self._twitch.settings.games_to_watch}
                campaigns.sort(key=lambda campaign: (
                    0 if campaign.game.name.lower() in selected else 1, policy.campaign_key(campaign),
                    wanted_games.index(campaign.game), campaign.remaining_minutes))
            elif CrossGameRewards.active(self._twitch.settings):
                selected = {name.lower() for name in self._twitch.settings.games_to_watch}
                campaigns.sort(key=lambda campaign: campaign.game.name.lower() not in selected)
            if not campaigns:
                return None
            order = getattr(self._twitch, "game_order", None)
            if isinstance(order, TemporaryGameOrder) and order.active:
                # Stable: the temporary dashboard order first, then the rules above.
                campaigns.sort(key=lambda campaign: order.rank(campaign.game.name))
            return campaigns[0]

        return None
