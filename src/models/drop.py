from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, cast

from dateutil.parser import isoparse

from src.auth.session_bundle import SessionError
from src.config.constants import MAX_EXTRA_MINUTES, UNCREDITED_RETRY
from src.config.operations import GQL_OPERATIONS
from src.config.settings import AutoClaimPolicy
from src.exceptions import GQLException, RequestInvalid
from src.i18n import _
from src.models.benefit import Benefit
from src.services.discord_service import DiscordNotifier
from src.services.telegram_service import TelegramNotifier
from src.utils import DropIgnoreReason


if TYPE_CHECKING:
    from src.config.constants import JsonType
    from src.config.settings import AutoClaimSettings
    from src.core.client import Twitch
    from src.models.campaign import DropsCampaign
    from src.models.channel import Channel


logger = logging.getLogger("TwitchDrops")
DIMS_PATTERN = re.compile(r"-\d+x\d+(?=\.(?:jpg|png|gif)$)", re.I)


def remove_dimensions(url: str) -> str:
    """Remove dimension suffix from Twitch image URLs (e.g., -285x380.jpg)."""
    return DIMS_PATTERN.sub("", url)


CLAIM_EVENT_GRACE = 60
ClaimKey = tuple[str, str]


class DropClaimLedger:
    """Account-local state for one-time drops, independent of inventory replacement."""

    def __init__(self) -> None:
        self.confirmed: set[ClaimKey] = set()
        self.in_flight: set[ClaimKey] = set()
        self.waiting: dict[ClaimKey, asyncio.TimerHandle] = {}
        self.completed_at: dict[ClaimKey, float] = {}
        self.uncertain_at: dict[ClaimKey, float] = {}
        self.event_refused_at: dict[ClaimKey, float] = {}

    def wait_for_event(self, twitch: Twitch, key: ClaimKey) -> None:
        """Re-read Twitch state once after the event grace period; never guess a claim ID."""
        if key in self.completed_at:
            return
        self.completed_at[key] = monotonic()

        def refresh() -> None:
            self.waiting.pop(key, None)
            current = twitch._drops.get(key[1])
            if (
                current is not None and current.campaign.id == key[0]
                and not current.is_claimed and current.claim_id is None
            ):
                twitch.request_inventory_refresh()

        self.waiting[key] = asyncio.get_running_loop().call_later(CLAIM_EVENT_GRACE, refresh)

    def cancel_wait(self, key: ClaimKey) -> None:
        self.completed_at.pop(key, None)
        if (timer := self.waiting.pop(key, None)) is not None:
            timer.cancel()

    def clear(self) -> None:
        for timer in self.waiting.values():
            timer.cancel()
        self.waiting.clear()
        self.completed_at.clear()
        self.uncertain_at.clear()
        self.event_refused_at.clear()
        self.in_flight.clear()
        self.confirmed.clear()


class BaseDrop:
    # Sitewide reward groups have an event title and separate names for their rewards.
    ignore_name_aliases: tuple[str, ...] = ()
    # Twitch refused the claim of the main loop; the next reload builds a new model.
    claim_refused: bool = False

    def __init__(
        self, campaign: DropsCampaign, data: JsonType, claimed_benefits: dict[str, datetime]
    ):
        self._twitch: Twitch = campaign._twitch
        self.id: str = data["id"]
        name = data.get("name")
        self.name: str = name if isinstance(name, str) else ""
        self.campaign: DropsCampaign = campaign
        self.benefits: list[Benefit] = [Benefit(b) for b in (data["benefitEdges"] or [])]
        self.starts_at: datetime = isoparse(data["startAt"])
        self.ends_at: datetime = isoparse(data["endAt"])
        self.claim_id: str | None = None
        self.is_claimed: bool = False
        if "self" in data:
            self.claim_id = data["self"]["dropInstanceID"]
            self.is_claimed = data["self"]["isClaimed"]
        elif (
            # If there's no self edge available, we can use claimed_benefits to determine
            # (with pretty good certainty) if this drop has been claimed or not.
            # To do this, we check if the benefitEdges appear in claimed_benefits, and then
            # deref their "lastAwardedAt" timestamps into a list to check against.
            # If the benefits were claimed while the drop was active,
            # the drop has been claimed too.
            (
                dts := [
                    claimed_benefits[bid]
                    for benefit in self.benefits
                    if (bid := benefit.id) in claimed_benefits
                ]
            )
            and all(self.starts_at <= dt < self.ends_at for dt in dts)
        ):
            self.is_claimed = True
        self.precondition_drops: list[str] = [d["id"] for d in (data["preconditionDrops"] or [])]
        self._claim_key = (self.campaign.id, self.id)
        ledger = getattr(self._twitch, "drop_claims", None)
        # Daily sitewide reward grants reuse IDs and have their own ledger.
        self._ledger = ledger if not self.quiet_claim and isinstance(ledger, DropClaimLedger) else None
        if self._ledger is not None and self._claim_key in self._ledger.confirmed:
            self.is_claimed = True

    def __repr__(self) -> str:
        if self.is_claimed:
            additional = ", claimed=True"
        elif self.can_earn():
            additional = ", can_earn=True"
        else:
            additional = ""
        return f"Drop({self.rewards_text()}{additional})"

    @property
    def preconditions_met(self) -> bool:
        campaign = self.campaign
        return all(
            (prerequisite := campaign.timed_drops.get(pid)) is not None
            and prerequisite.is_claimed
            for pid in self.precondition_drops
        )

    @property
    def ignore_reason(self) -> DropIgnoreReason | None:
        """Return why this unclaimed drop is ignored, if applicable."""
        if self.is_claimed:
            return None
        return self.campaign.get_drop_ignore_reason(self.id)

    @property
    def is_directly_ignored(self) -> bool:
        """Return whether this drop's name directly matches a configured keyword."""
        reason = self.ignore_reason
        return reason is not None and reason.kind == "keyword"

    @property
    def is_ignored(self) -> bool:
        """Return whether this drop is ignored directly or by a blocked dependency."""
        return self.ignore_reason is not None

    @property
    def is_mineable(self) -> bool:
        """Return whether this drop still contributes to a useful reward branch."""
        return not self.is_claimed and self.campaign.is_drop_mineable(self.id)

    def _on_state_changed(self) -> None:
        raise NotImplementedError

    def _base_earn_conditions(self) -> bool:
        # define when a drop can be earned or not
        return (
            self.is_mineable  # unclaimed and contributes to a nonignored reward branch
            and self.preconditions_met  # preconditions are met
        )

    def _base_can_earn(self) -> bool:
        # cross-participates in can_earn and can_earn_within handling, where a timeframe is added
        return (
            self._base_earn_conditions()
            # is within the timeframe
            and self.starts_at <= datetime.now(UTC) < self.ends_at
        )

    def _can_earn_within(self, stamp: datetime) -> bool:
        # NOTE: This does not check the campaign's eligibility or active status
        return (
            self._base_earn_conditions()
            and self.ends_at > datetime.now(UTC)
            and self.starts_at < stamp
        )

    def can_earn(self, channel: Channel | None = None, ignore_channel_status: bool = False) -> bool:
        return self._base_can_earn() and self.campaign._base_can_earn(
            channel, ignore_channel_status
        )

    @property
    def claim_requires_account_link(self) -> bool:
        """Require linking unless every benefit in the claim is a badge or emote."""
        # Twitch claims the entire drop in one request, including any game rewards.
        return not self.campaign.linked and not (
            self.benefits and all(benefit.type.is_badge_or_emote() for benefit in self.benefits)
        )

    @property
    def can_claim(self) -> bool:
        # https://help.twitch.tv/s/article/mission-based-drops?language=en_US#claiming
        # "If you are unable to claim the Drop in time, you will be able to claim it
        # from the Drops Inventory page until 24 hours after the Drops campaign has ended."
        return (
            self.claim_id is not None
            and not self.is_claimed
            and datetime.now(UTC) < self.campaign.ends_at + timedelta(hours=24)
            and not self.claim_requires_account_link
        )

    @property
    def auto_claim_enabled(self) -> bool:
        policy = getattr(self._twitch.settings, "auto_claim", None)
        return not isinstance(policy, dict) or AutoClaimPolicy.enabled_for(
            cast("AutoClaimSettings", policy), self.campaign.game.id, self.campaign.id
        )

    @property
    def can_auto_claim(self) -> bool:
        return self.can_claim and self.auto_claim_enabled

    def update_claim(self, claim_id: str) -> None:
        """Update the claim ID for this drop."""
        self.claim_id = claim_id
        if self._ledger is not None:
            self._ledger.cancel_wait(self._claim_key)

    async def generate_claim(self) -> None:
        # claim IDs now appear to be constructed from other IDs we have access to
        # Format: UserID#CampaignID#DropID
        # NOTE: This marks a drop as a ready-to-claim, so we may want to later ensure
        # its mining progress is finished first
        auth_state = await self.campaign._twitch.get_auth()
        self.claim_id = f"{auth_state.user_id}#{self.campaign.id}#{self.id}"

    def rewards_text(self, delim: str = ", ") -> str:
        return delim.join(benefit.name for benefit in self.benefits if benefit.name) or self.name

    def has_wanted_unclaimed_benefits(self, allowed_benefits: dict[str, bool]) -> bool:
        return len(self.get_wanted_unclaimed_benefits(allowed_benefits)) > 0

    def get_wanted_unclaimed_benefits(self, allowed_benefits: dict[str, bool]) -> list[str]:
        if self.is_claimed or not self.is_mineable:
            return []
        return [benefit.name for benefit in self.benefits if benefit.is_wanted(allowed_benefits)]

    # Reward drops announce grants from grantCount, not from the claim (see RewardCampaign).
    quiet_claim: bool = False
    single_attempt_claim: bool = False

    async def claim(self, *, retry: bool = False) -> bool:
        ledger, key = self._ledger, self._claim_key
        if ledger is not None and key in ledger.confirmed:
            self.is_claimed = True
            self.claim_refused = False
            return True
        if not self.auto_claim_enabled or self.is_claimed:
            return self.is_claimed
        if ledger is not None:
            if key in ledger.in_flight or key in ledger.uncertain_at:
                return False
            ledger.in_flight.add(key)
        try:
            result = await self._claim()
        except RequestInvalid:
            return self.is_claimed
        except (SessionError, GQLException) as exc:
            if isinstance(exc, SessionError) and exc.code not in ("REQUEST", "RESPONSE"):
                raise
            # Only a new inventory request can reconcile an ambiguous write. A queued
            # policy update, duplicate websocket event or already-running read cannot.
            if ledger is not None:
                ledger.uncertain_at[key] = monotonic()
            result = False
        else:
            # Only an explicit claim status can decide a refusal. A concurrent
            # reload begun before the event reply cannot count as its follow-up.
            if ledger is not None and not result:
                if not retry:
                    ledger.event_refused_at[key] = monotonic()
                elif key not in ledger.event_refused_at:
                    self.claim_refused = True
        finally:
            if ledger is not None:
                ledger.in_flight.discard(key)
        if result and not self.is_claimed:
            self.is_claimed = True
            self.claim_refused = False
            if ledger is not None:
                ledger.event_refused_at.pop(key, None)
                ledger.confirmed.add(key)
                ledger.cancel_wait(key)
                # A reload may have installed another object while the request was pending.
                current = self._twitch._drops.get(self.id)
                if current is not None and current is not self and current._claim_key == key:
                    current.reconcile_claim()
            self.campaign.progress_revision += 1
            # A mixed campaign can still earn unwanted rewards after its last
            # wanted claim. Rebuild policy so fallback can take over promptly.
            self._twitch.request_games_update()
            if not self.quiet_claim:
                await self._announce_claim()
        elif not result and not self.claim_requires_account_link:
            logger.error(f"Drop claim has potentially failed! Drop ID: {self.id}")
        return result

    async def retry_claim(self) -> bool:
        """After a reload or re-plan, report whether the queue and dependents changed."""
        was_refused = self.claim_refused
        await self.claim(retry=True)
        return self.claim_refused != was_refused

    async def _announce_claim(self, progress: str | None = None) -> None:
        """Print the claim, refresh the GUI and send the claim notifications.

        progress replaces the "claimed/total" suffix, which means nothing for a grant.
        """
        if progress is None:
            progress = f"{self.campaign.claimed_drops}/{self.campaign.total_drops}"
        claim_text = f"{self.campaign.game.name}\n{self.rewards_text()} ({progress})"
        # two different claim texts, becase a new line after the game name
        # looks ugly in the output window - replace it with a space
        self._twitch.print(
            _.t["status"]["claimed_drop"].format(drop=claim_text.replace("\n", " "))
        )
        await self._twitch.gui.broadcast_wanted_items_now()
        if self._claim_notifications_enabled():
            await self._send_telegram_notification()
            await self._send_discord_notification()

    def _claim_notifications_enabled(self) -> bool:
        """Only an explicit opt-out disables claim alerts; settings problems cannot block a claim."""
        events = getattr(self._twitch.settings, "notification_events", None)
        return not isinstance(events, dict) or events.get("drop_claimed") is not False

    async def _send_telegram_notification(self) -> None:
        """Notify once per successful claim without affecting the claim result."""
        try:
            bot_token = self._twitch.settings.telegram_bot_token
            chat_id = self._twitch.settings.telegram_chat_id
            if bot_token and chat_id:
                await TelegramNotifier(bot_token, chat_id, diagnostics=getattr(self._twitch, "diagnostics", None)).notify_drop_claimed(self)
        except Exception as e:
            logger.warning("Failed to send Telegram notification: %s", e)

    async def _send_discord_notification(self) -> None:
        """Notify on the shared claim transition; transport failures cannot undo it."""
        try:
            webhook_url = self._twitch.settings.discord_webhook_url
            if webhook_url:
                await DiscordNotifier(
                    webhook_url, diagnostics=getattr(self._twitch, "diagnostics", None)
                ).notify_drop_claimed(self)
        except Exception:
            # Exception messages may contain the URL's secret token.
            logger.warning("Failed to send Discord notification")

    async def _claim(self) -> bool:
        """
        Return a confirmed outcome. Missing or malformed results require reconciliation.
        """
        if self.is_claimed:
            return True
        if not self.can_claim:
            raise RequestInvalid()
        operation = GQL_OPERATIONS["ClaimDrop"].with_variables(
            {"input": {"dropInstanceID": self.claim_id}}
        )
        operation.single_attempt = self.single_attempt_claim
        operation.dispatch_allowed = lambda: self.can_auto_claim
        response = await self._twitch.gql_request(operation)
        data = response.get("data") if isinstance(response, dict) and not response.get("errors") else None
        claim = data.get("claimDropRewards") if isinstance(data, dict) and not data.get("errors") else None
        status = claim.get("status") if isinstance(claim, dict) else None
        if (
            not isinstance(status, str) or not re.fullmatch(r"[A-Z][A-Z_0-9]*", status)
            or status in ("PENDING", "UNKNOWN")
        ):
            raise GQLException("Unconfirmed claim status")
        return status in ("ELIGIBLE_FOR_ALL", "DROP_INSTANCE_ALREADY_CLAIMED")


class TimedDrop(BaseDrop):
    def __init__(
        self, campaign: DropsCampaign, data: JsonType, claimed_benefits: dict[str, datetime]
    ):
        super().__init__(campaign, data, claimed_benefits)
        self.real_current_minutes: int = (
            "self" in data and data["self"]["currentMinutesWatched"] or 0
        )
        self.required_minutes: int = data["requiredMinutesWatched"]
        self.extra_current_minutes: int = 0
        self._claim_completion_observed = self.real_current_minutes >= self.required_minutes
        self._deferred_claim_at: float | None = None
        # This attempt can reach the limit long before the next inventory read.
        self._cutoff_at: datetime | None = None
        # Carried across reloads by retain_uncredited_hold.
        self._uncredited_since: datetime | None = None
        self._uncredited_until: datetime | None = None
        if self.is_claimed:
            # claimed drops may report inconsistent current minutes, so we need to overwrite them
            self.real_current_minutes = self.required_minutes

    def __repr__(self) -> str:
        if self.is_claimed:
            additional = ", claimed=True"
        elif self.can_earn():
            additional = ", can_earn=True"
        else:
            additional = ""
        if 0 < self.current_minutes < self.required_minutes:
            minutes = f", {self.current_minutes}/{self.required_minutes}"
        else:
            minutes = ""
        return f"Drop({self.rewards_text()}{minutes}{additional})"

    @property
    def current_minutes(self) -> int:
        return self.real_current_minutes + self.extra_current_minutes

    @property
    def is_watch_drop(self) -> bool:
        """Return whether this drop can be earned by watching a stream."""
        return self.required_minutes > 0

    def reconcile_claim(self, fetch_started_at: float | None = None) -> None:
        """Reconcile after the last inventory-fetch await, before publishing this model."""
        ledger, key = self._ledger, self._claim_key
        if ledger is None:
            return
        refused = ledger.event_refused_at.get(key)
        if refused is not None and fetch_started_at is not None and fetch_started_at > refused:
            del ledger.event_refused_at[key]
        uncertain = ledger.uncertain_at.get(key)
        if (
            uncertain is not None and fetch_started_at is not None and fetch_started_at > uncertain
            and (self.is_claimed or self.claim_id is not None)
        ):
            del ledger.uncertain_at[key]
            if self.is_claimed:
                ledger.confirmed.add(key)
        if key in ledger.confirmed:
            self.is_claimed = True
            self.claim_refused = False
            self.real_current_minutes = self.required_minutes
            self.extra_current_minutes = 0
            self.campaign.progress_revision += 1
        observed = ledger.completed_at.get(key)
        if observed is not None and not self.is_claimed:
            # A replacement can carry the claim ID but still have stale minutes.
            if (
                key not in ledger.waiting and fetch_started_at is not None
                and fetch_started_at > observed and self.real_current_minutes < self.required_minutes
                and self.claim_id is None
            ):
                ledger.cancel_wait(key)
            else:
                self._claim_completion_observed = True
                self.real_current_minutes = self.required_minutes
                self.extra_current_minutes = 0
        if self.is_claimed or self.claim_id is not None:
            ledger.cancel_wait(key)

    @property
    def completion_reported(self) -> bool:
        return (
            self._ledger is not None and self._claim_key in self._ledger.completed_at
            and self.claim_id is None and not self.is_claimed
        )

    @property
    def automatic_claim_expected(self) -> bool:
        """Keep a chain eligible while awaiting the event or its automatic claim reply."""
        return (
            self._ledger is not None and not self.is_claimed and not self.claim_refused
            and (
                self._claim_key in self._ledger.in_flight
                or (self.completion_reported and self._claim_key in self._ledger.waiting)
            )
            and self.auto_claim_enabled and not self.claim_requires_account_link
        )

    @property
    def claim_unlocks_next(self) -> bool:
        """Whether a pending automatic claim opens another drop in this campaign."""
        return self.automatic_claim_expected and any(
            self.id in drop.precondition_drops and drop.opens_after_claim
            for drop in self.campaign.watch_drops
        )

    @property
    def opens_after_claim(self) -> bool:
        """Whether only pending automatic claims keep this drop from being earned now."""
        others = [self.campaign.timed_drops.get(pid) for pid in self.precondition_drops]
        return (
            self.is_mineable and self.starts_at <= datetime.now(UTC) < self.ends_at
            and any(other is not None and other.automatic_claim_expected for other in others)
            # Another prerequisite may be waiting for its own claim.
            and all(
                other is not None and (other.is_claimed or other.automatic_claim_expected)
                for other in others
            )
        )

    def report_twitch_minutes(self, minutes: int) -> None:
        """Only direct readings can start or correct a live completion, never estimates."""
        if type(minutes) is not int or minutes < 0 or self.is_claimed:
            return
        if self.completion_reported and minutes < self.required_minutes:
            assert self._ledger is not None
            self._ledger.cancel_wait(self._claim_key)
            self._claim_completion_observed = False
            self._twitch.request_games_update()
        self.update_minutes(minutes)
        if (
            self._ledger is None or not self.is_watch_drop or minutes < self.required_minutes
            or self.completion_reported or not self.preconditions_met
            or self._claim_completion_observed and self.claim_id is not None
        ):
            return
        self._claim_completion_observed = True
        if self.claim_id is None:
            self._ledger.wait_for_event(self._twitch, self._claim_key)
        # The confirmed claim re-plans with the next drop open.
        if not self.claim_unlocks_next:
            self._twitch.request_games_update()
        self._on_state_changed()

    @property
    def awaiting_account_link(self) -> bool:
        """Return whether a watch drop finished earning and must wait for linking."""
        return (
            not self.is_claimed
            and self.is_watch_drop
            and self._claim_completion_observed
            and self.claim_requires_account_link
        )

    @property
    def claim_held(self) -> bool:
        """An earned reward is available in Twitch inventory for manual claiming."""
        return self._claim_completion_observed and self.can_claim and not self.auto_claim_enabled

    @property
    def waiting_for_claim(self) -> bool:
        """Check for a held or refused claim anywhere in the unclaimed prerequisite chain."""
        if (
            not self.precondition_drops or not self.is_mineable or self.ends_at <= datetime.now(UTC)
        ):
            return False
        pending = list(self.precondition_drops)
        seen = {self.id}
        while pending:
            prerequisite_id = pending.pop()
            if prerequisite_id in seen:
                continue
            seen.add(prerequisite_id)
            prerequisite = self.campaign.timed_drops.get(prerequisite_id)
            if prerequisite is not None and not prerequisite.is_claimed:
                if prerequisite.claim_held or prerequisite.claim_refused:
                    return True
                pending.extend(prerequisite.precondition_drops)
        return False

    @property
    def remaining_minutes(self) -> int:
        return self.required_minutes - self.current_minutes

    @property
    def total_required_minutes(self) -> int:
        return self._total_chain_minutes(remaining=False, visiting=frozenset())

    @property
    def total_remaining_minutes(self) -> int:
        return self._total_chain_minutes(remaining=True, visiting=frozenset())

    def _total_chain_minutes(
        self, *, remaining: bool, visiting: frozenset[str]
    ) -> int:
        """Return the longest prerequisite chain without recursing through cycles."""
        if self.id in visiting or remaining and self.is_claimed:
            return 0

        next_visiting = visiting | {self.id}
        prerequisite_minutes = (
            prerequisite._total_chain_minutes(
                remaining=remaining, visiting=next_visiting
            )
            for prerequisite_id in self.precondition_drops
            if (prerequisite := self.campaign.timed_drops.get(prerequisite_id))
            is not None
        )
        own_minutes = self.remaining_minutes if remaining else self.required_minutes
        return own_minutes + max(prerequisite_minutes, default=0)

    @property
    def progress(self) -> float:
        if self.current_minutes <= 0 or not self.is_watch_drop:
            return 0.0
        elif self.current_minutes >= self.required_minutes:
            return 1.0
        return self.current_minutes / self.required_minutes

    @property
    def availability(self) -> float:
        import math

        now = datetime.now(UTC)
        if self.is_watch_drop and self.total_remaining_minutes > 0 and now < self.ends_at:
            return ((self.ends_at - now).total_seconds() / 60) / self.total_remaining_minutes
        return math.inf

    def _base_earn_conditions(self) -> bool:
        return (
            super()._base_earn_conditions()
            and self.is_watch_drop
            and not self.awaiting_account_link
            and not self.completion_reported
            and not self.claim_held
            and not self.claim_refused
            # NOTE: This may be a bad idea, as it invalidates the can_earn status
            # and provides no way to recover from this state until the next reload
            # (which may then hold the drop, see retain_uncredited_hold).
            and self.extra_current_minutes < MAX_EXTRA_MINUTES
        )

    def _base_can_earn(self) -> bool:
        return super()._base_can_earn() and not self._held_at(datetime.now(UTC))

    def _can_earn_within(self, stamp: datetime) -> bool:
        # A hold ends like a later start, so a drop released before the stamp stays wanted.
        return super()._can_earn_within(stamp) and not self._held_at(stamp)

    def _held_at(self, stamp: datetime) -> bool:
        return self._uncredited_until is not None and stamp < self._uncredited_until

    def _on_state_changed(self) -> None:
        self._twitch.gui.inv.update_drop(self)

    def _update_real_minutes(self, delta: int) -> None:
        if delta == 0 or self.real_current_minutes + delta < 0 or not self.can_earn():
            return
        if self.real_current_minutes + delta < self.required_minutes:
            self.real_current_minutes += delta
        else:
            self.real_current_minutes = self.required_minutes
        self.extra_current_minutes = 0
        # A cutoff counts only at the minutes it was seen at.
        self._uncredited_since = None
        self._cutoff_at = None
        self._on_state_changed()

    def defer_claim(self, claim_id: str) -> None:
        """Retain an authoritative completion without sending a claim mutation."""
        if self._claim_completion_observed and self.claim_id == claim_id:
            return
        # The claim event can arrive before the final minute update. Ordinary minute
        # updates can apply sibling deltas and cannot establish claim readiness.
        self._remember_deferred_claim(claim_id, monotonic())
        self.campaign.progress_revision += 1
        self._twitch.request_games_update()
        self._on_state_changed()

    def retain_deferred_claim(self, previous: TimedDrop, fetch_started_at: float) -> None:
        """Carry a websocket completion received while the inventory was being fetched."""
        observed_at = previous._deferred_claim_at
        claim_id = previous.claim_id
        if (
            observed_at is not None and observed_at >= fetch_started_at
            and claim_id is not None and self.claim_id in (None, claim_id)
            and self.campaign.id == previous.campaign.id
            and not self.is_claimed and not previous.is_claimed
        ):
            self._remember_deferred_claim(claim_id, observed_at)

    def _remember_deferred_claim(self, claim_id: str, observed_at: float) -> None:
        self.update_claim(claim_id)
        self._deferred_claim_at = observed_at
        self._claim_completion_observed = True
        self.real_current_minutes = self.required_minutes
        self.extra_current_minutes = 0

    def retain_uncredited_hold(self, previous: TimedDrop) -> None:
        """Hold a drop that Twitch did not credit through two extra-minute cutoffs."""
        if (
            self.is_claimed
            or previous.is_claimed
            or self.campaign.id != previous.campaign.id
            or self.real_current_minutes != previous.real_current_minutes
        ):
            return
        now = datetime.now(UTC)
        # Never skip the last attempt that can still finish before the drop or its campaign
        # ends (one cutoff of slack). Each reload applies this again to a kept hold.
        last_start = min(self.ends_at, self.campaign.ends_at) - timedelta(
            minutes=self.remaining_minutes + MAX_EXTRA_MINUTES
        )
        until = previous._uncredited_until
        if until is not None and now < until:
            if now < last_start:
                self._uncredited_until = min(until, last_start)
            return
        # Compare the attempts, not the times at which inventory happened to refresh.
        since = previous._uncredited_since
        cutoff = previous._cutoff_at
        if cutoff is None:
            if since is not None and now - since < UNCREDITED_RETRY:
                self._uncredited_since = since
            return
        if now - cutoff >= UNCREDITED_RETRY:
            return
        if since is None or cutoff - since >= UNCREDITED_RETRY:
            self._uncredited_since = cutoff
            return
        until = min(now + UNCREDITED_RETRY, last_start)
        if until <= now:
            return
        self._uncredited_until = until
        logger.info(
            'Twitch did not credit "%s" (%s) in two attempts of %d minutes; retrying after %s',
            self.name, self.campaign.game.name, MAX_EXTRA_MINUTES,
            until.astimezone().strftime("%Y-%m-%d %H:%M"),
        )

    def _bump_minutes(self, channel: Channel | None) -> bool:
        if self.can_earn(channel):
            self.extra_current_minutes += 1
            self._on_state_changed()
            if self.extra_current_minutes >= MAX_EXTRA_MINUTES:
                self._cutoff_at = datetime.now(UTC)
                return True
        return False

    async def claim(self, *, retry: bool = False) -> bool:
        result = await super().claim(retry=retry)
        if result:
            self.real_current_minutes = self.required_minutes
            self.extra_current_minutes = 0
        # Never broadcast an older campaign over a replacement installed during the claim.
        current = self._twitch._drops.get(self.id) if self._ledger is not None else self
        if current is not None and current._claim_key == self._claim_key:
            current._on_state_changed()
        return result

    async def _announce_claim(self, progress: str | None = None) -> None:
        # The regular claim is already confirmed. Save before dashboard or
        # notification awaits, which shutdown/account replacement can cancel.
        if not self.quiet_claim:
            self._twitch.drop_history.record(self, self.campaign)
        await super()._announce_claim(progress)

    def record_grant(self, number: int) -> bool:
        # A daily goal repeats under one drop ID, so each grant gets its own history entry.
        return self._twitch.drop_history.record(self, self.campaign, f"{self.id}#{number}")

    async def announce_grant(self, number: int) -> None:
        """Notify about a reward Twitch has already granted."""
        await self._announce_claim(f"#{number}")

    def display(self, *, countdown: bool = True, subone: bool = False) -> None:
        """Display this drop in the GUI with progress information."""
        self._twitch.gui.display_drop(self, countdown=countdown, subone=subone)

    def update_minutes(self, new_minutes: int) -> None:
        """Update the current watched minutes for this drop."""
        # Even an unchanged observation supersedes an older in-flight poll.
        self.campaign.progress_revision += 1
        delta: int = new_minutes - self.real_current_minutes
        if delta == 0:
            return
        elif self.real_current_minutes + delta < 0:
            delta = -self.real_current_minutes
        elif self.real_current_minutes + delta > self.required_minutes:
            delta = self.required_minutes - self.real_current_minutes
        self.campaign._update_real_minutes(delta)
