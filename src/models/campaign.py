from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from functools import cached_property
from itertools import chain
from typing import TYPE_CHECKING

from dateutil.parser import isoparse

from src.config.constants import MINING_LOOKAHEAD, State
from src.config.reward_priority import CrossGameRewards, RewardPriority
from src.models.channel import Channel
from src.models.drop import TimedDrop
from src.models.game import Game
from src.utils import DropIgnoreEvaluation, DropIgnorePolicy, DropIgnoreReason


if TYPE_CHECKING:
    from collections import abc

    from src.config.constants import JsonType
    from src.core.client import Twitch


logger = logging.getLogger("TwitchDrops")


class DropsCampaign:
    drop_type: type[TimedDrop] = TimedDrop

    def __init__(self, twitch: Twitch, data: JsonType, claimed_benefits: dict[str, datetime]):
        self._twitch: Twitch = twitch
        # Shared progress updates can affect every eligible sibling drop.
        self.progress_revision: int = 0
        self.id: str = data["id"]
        self.campaign_url: str = f"https://www.twitch.tv/drops/campaigns?dropID={self.id}"
        self.name: str = data["name"]
        self.game: Game = Game(data["game"])
        self.linked: bool = data["self"]["isAccountConnected"]
        self.link_url: str = data["accountLinkURL"]
        # campaign's image actually comes from the game object
        # we use regex to get rid of the dimensions part (ex. ".../game_id-285x380.jpg")
        self.starts_at: datetime = isoparse(data["startAt"])
        self.ends_at: datetime = isoparse(data["endAt"])
        self._valid: bool = data["status"] != "EXPIRED"
        allowed: JsonType = data["allow"]
        self.allowed_channels: list[Channel] = (
            [Channel.from_acl(twitch, channel_data) for channel_data in allowed["channels"]]
            if allowed["channels"] and allowed.get("isEnabled", True)
            else []
        )
        self.timed_drops: dict[str, TimedDrop] = {
            drop_data["id"]: self.drop_type(self, drop_data, claimed_benefits)
            for drop_data in data["timeBasedDrops"]
        }
        self._drop_ignore_cache_key: (
            tuple[tuple[str, ...], tuple[tuple[str, bool], ...], bool] | None
        ) = None
        self._drop_ignore_cache: DropIgnoreEvaluation | None = None

    @property
    def skips_drops_flag(self) -> bool:
        """Whether progress does not need the channel's drops-enabled flag."""
        return self.game.is_special()

    def can_progress_on(self, channel: Channel) -> bool:
        """Whether this campaign progresses on the channel given its drops-enabled flag."""
        return self.skips_drops_flag or channel.drops_enabled

    def __repr__(self) -> str:
        return f"Campaign({self.game!s}, {self.name}, {self.claimed_drops}/{self.total_drops})"

    @property
    def drops(self) -> abc.Iterable[TimedDrop]:
        return self.timed_drops.values()

    @cached_property
    def watch_drops(self) -> tuple[TimedDrop, ...]:
        """Return drops that can be earned by watching a stream."""
        return tuple(drop for drop in self.drops if drop.is_watch_drop)

    @property
    def ignored(self) -> bool:
        """Whether the user chose not to mine this campaign (Inventory "Ignore campaign")."""
        ignored_ids = getattr(self._twitch.settings, "ignored_campaigns", None)
        return isinstance(ignored_ids, list) and self.id in ignored_ids

    def _drop_ignore_evaluation(self) -> DropIgnoreEvaluation:
        """Cache the policy against keywords, claim state and the campaign toggle."""
        keywords = tuple(
            DropIgnorePolicy.normalize_keywords(
                getattr(self._twitch.settings, "drop_name_blacklist", [])
            )
        )
        claimed_state = tuple((drop.id, drop.is_claimed) for drop in self.drops)
        ignored = self.ignored
        cache_key = (keywords, claimed_state, ignored)
        if cache_key != self._drop_ignore_cache_key or self._drop_ignore_cache is None:
            policy = DropIgnorePolicy(keywords)
            self._drop_ignore_cache = policy.evaluate(tuple(self.drops), campaign_ignored=ignored)
            self._drop_ignore_cache_key = cache_key
        return self._drop_ignore_cache

    @property
    def mineable_drop_ids(self) -> frozenset[str]:
        """Return unclaimed drops that still contribute to a mineable reward branch."""
        return self._drop_ignore_evaluation().mineable_ids

    @property
    def mineable_watch_drops(self) -> tuple[TimedDrop, ...]:
        """Return watch drops that the miner still needs for useful branches."""
        mineable_ids = self.mineable_drop_ids
        return tuple(drop for drop in self.watch_drops if drop.id in mineable_ids)

    @property
    def mining_targets(self) -> tuple[TimedDrop, ...]:
        """Limit a strict list exception to matching rewards and their prerequisites."""
        drops = self.mineable_watch_drops
        allowed = CrossGameRewards.restriction(self._twitch.settings, self.game.name)
        if allowed is None:
            return drops

        # Each gate must be able to open before its own deadline. Parallel
        # prerequisites do not have to overlap once one of them is claimed.
        earliest = max(datetime.now(UTC), self.starts_at)
        starts = {drop.id: max(earliest, drop.starts_at, drop._uncredited_until or earliest)
                  for drop in drops}
        branches = self._drop_ignore_evaluation().branches
        available = {
            drop.id for drop in drops
            if all(starts.get(pid, self.ends_at) < min(drop.ends_at, self.ends_at) for pid in branches[drop.id])
            and not (drop.awaiting_account_link or drop.claim_held or drop.claim_refused)
        }
        targets: set[str] = set()
        for drop in drops:
            if (branch := branches.get(drop.id)) and branch <= available and any(
                benefit.is_wanted(allowed) for benefit in drop.benefits
            ):
                targets.update(branch)
        return tuple(drop for drop in drops if drop.id in targets)

    def get_drop_ignore_reason(self, drop_id: str) -> DropIgnoreReason | None:
        """Return the ignore reason for a drop, if one applies."""
        return self._drop_ignore_evaluation().reasons.get(drop_id)

    def is_drop_mineable(self, drop_id: str) -> bool:
        """Return whether an unclaimed drop is part of a useful reward branch."""
        return drop_id in self.mineable_drop_ids

    @property
    def time_triggers(self) -> set[datetime]:
        """Known watch windows, independent of preferences that may change later."""
        triggers: set[datetime] = set()
        if self.expired:
            return triggers
        now = datetime.now(UTC)
        for drop in self.watch_drops:
            start = max(self.starts_at, drop.starts_at)
            if drop._uncredited_until is not None:
                start = max(start, drop._uncredited_until)
            end = min(self.ends_at, drop.ends_at)
            if drop.is_claimed or end <= max(now, start):
                continue
            triggers.update((start, end))
            if start >= now + MINING_LOOKAHEAD:
                # can_earn_within uses a strict start < horizon comparison.
                triggers.add(start - MINING_LOOKAHEAD + timedelta.resolution)
        return triggers

    @property
    def active(self) -> bool:
        return self._valid and self.starts_at <= datetime.now(UTC) < self.ends_at

    @property
    def upcoming(self) -> bool:
        return self._valid and datetime.now(UTC) < self.starts_at

    @property
    def expired(self) -> bool:
        return not self._valid or self.ends_at <= datetime.now(UTC)

    @property
    def total_drops(self) -> int:
        return len(self.watch_drops)

    @property
    def eligible(self) -> bool:
        return (
            self.linked
            or self.has_badge_or_emote
            or getattr(self._twitch.settings, "allow_unlinked_campaigns", False) is True
        )

    @cached_property
    def has_badge_or_emote(self) -> bool:
        return any(
            benefit.type.is_badge_or_emote() for drop in self.drops for benefit in drop.benefits
        )

    @property
    def finished(self) -> bool:
        return all(drop.is_claimed for drop in self.watch_drops)

    @property
    def mining_finished(self) -> bool:
        """Return whether the miner has no nonignored reward branch left to pursue."""
        return not self.mineable_drop_ids

    @property
    def claimed_drops(self) -> int:
        return sum(drop.is_claimed for drop in self.watch_drops)

    @property
    def remaining_drops(self) -> int:
        return sum(not drop.is_claimed for drop in self.watch_drops)

    @property
    def ignored_drops(self) -> int:
        """Return unclaimed watch drops ignored directly or by dependency."""
        return sum(drop.is_ignored for drop in self.watch_drops)

    @property
    def skipped_drops(self) -> int:
        """Return unclaimed prerequisite drops no longer needed by a reward branch."""
        return sum(
            not drop.is_claimed and not drop.is_ignored and not drop.is_mineable
            for drop in self.watch_drops
        )

    @property
    def required_minutes(self) -> int:
        return max((drop.total_required_minutes for drop in self.mineable_watch_drops), default=0)

    @property
    def remaining_minutes(self) -> int:
        return max(
            (drop.total_remaining_minutes for drop in self.mineable_watch_drops),
            default=0,
        )

    @property
    def progress(self) -> float:
        watch_drops = self.watch_drops
        return sum(drop.progress for drop in watch_drops) / len(watch_drops) if watch_drops else 0.0

    @property
    def availability(self) -> float:
        return min(
            (drop.availability for drop in self.mineable_watch_drops),
            default=float("inf"),
        )

    @property
    def first_drop(self) -> TimedDrop | None:
        drops: list[TimedDrop] = sorted(
            (drop for drop in self.mining_targets if drop.can_earn()),
            key=lambda d: d.remaining_minutes,
        )
        policy = RewardPriority(self._twitch.settings)
        if policy.enabled:
            drops.sort(key=policy.drop_key)
        return drops[0] if drops else None

    def _update_real_minutes(self, delta: int) -> None:
        for drop in self.drops:
            drop._update_real_minutes(delta)
        if (first_drop := self.first_drop) is not None:
            first_drop.display()

    def _base_can_earn(
        self, channel: Channel | None = None, ignore_channel_status: bool = False
    ) -> bool:
        return (
            self.eligible  # account is eligible
            and self.active  # campaign is active (and valid)
            and (
                channel is None
                or (  # channel isn't specified,
                    # or there's no ACL, or the channel is in the ACL
                    (not self.allowed_channels or channel in self.allowed_channels)
                    # and the channel plays the campaign's game, or is a live
                    # participant in a special-category campaign with an ACL
                    and (
                        ignore_channel_status
                        or channel.game is not None
                        and channel.game == self.game
                        or (
                            channel.online
                            and self.game.is_special()
                            and bool(self.allowed_channels)
                        )
                    )
                )
            )
        )

    def get_drop(self, drop_id: str) -> TimedDrop | None:
        """Get a specific drop by ID from this campaign."""
        return self.timed_drops.get(drop_id)

    def preconditions_chain(self) -> set[str]:
        """Return prerequisite IDs that still participate in mineable branches."""
        mineable_ids = self.mineable_drop_ids
        return set(
            chain.from_iterable(
                (
                    prerequisite_id
                    for prerequisite_id in drop.precondition_drops
                    if prerequisite_id in mineable_ids
                )
                for drop in self.drops
                if drop.id in mineable_ids
            )
        )

    def can_earn(self, channel: Channel | None = None, ignore_channel_status: bool = False) -> bool:
        # True if any of the containing drops can be earned, or a claim is about to open one:
        # leaving in those seconds would end Manual Mode and switch game.
        return self._base_can_earn(channel, ignore_channel_status) and any(
            drop._base_can_earn() or drop.claim_unlocks_next for drop in self.mining_targets
        )

    def can_earn_within(self, stamp: datetime) -> bool:
        # Same as can_earn, but doesn't check the channel
        # and uses a future timestamp to see if we can earn this campaign later
        return (
            self.eligible
            and self._valid
            and self.ends_at > datetime.now(UTC)
            and self.starts_at < stamp
            and any(
                drop._can_earn_within(stamp) or drop.claim_unlocks_next for drop in self.mining_targets
            )
        )

    def bump_minutes(self, channel: Channel) -> None:
        """
        Estimate minutes for the targets of this campaign.
        Used when websocket updates aren't available.
        """
        # An incidental reward must not force a channel switch at the estimate cap.
        if any(drop._bump_minutes(channel) for drop in self.mining_targets):
            # Executes if any drop's extra_current_minutes reach MAX_ESTIMATED_MINUTES
            # TODO: Figure out a better way to handle this case
            logger.warning(
                f'At least one of the drops in campaign "{self.name}({self.game.name})" '
                "has reached the maximum extra minutes limit!"
            )
            self._twitch.change_state(State.CHANNEL_SWITCH)
        if (first_drop := self.first_drop) is not None:
            first_drop.display()

    def has_wanted_unclaimed_benefits(self, allowed_benefits: dict[str, bool]) -> bool:
        return any(drop.has_wanted_unclaimed_benefits(allowed_benefits) for drop in self.drops)
