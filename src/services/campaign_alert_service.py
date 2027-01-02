"""Optional alert when a wanted campaign with unclaimed drops is about to end."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from dateutil.parser import isoparse

from src.config.constants import MINING_LOOKAHEAD
from src.config.reward_priority import CrossGameRewards
from src.services.notification_targets import NotificationTargets
from src.services.stream_selector import StreamSelector
from src.utils import json_save


if TYPE_CHECKING:
    from src.core.client import Twitch
    from src.models.campaign import DropsCampaign
    from src.services.discord_service import DiscordNotifier
    from src.services.telegram_service import TelegramNotifier


logger = logging.getLogger("TwitchDrops")


class CampaignEndingAlerts:
    """Send one Discord/Telegram alert per campaign that ends within ``WINDOW``.

    Only campaigns of wanted games that still have drops TDM would mine are reported. A
    campaign counts as alerted once any provider accepts the alert.
    Alerted account/campaign pairs are kept in ``campaign_alerts.json`` (with their end time, so
    entries expire) so a restart does not repeat an alert.
    """

    WINDOW = timedelta(hours=24)
    FILENAME = "campaign_alerts.json"

    def __init__(self, twitch: Twitch, data_dir: Path) -> None:
        self._twitch = twitch
        self._path = data_dir / self.FILENAME
        self._alerted: dict[str, datetime] = self._load()
        self._task: asyncio.Task[None] | None = None

    def _load(self) -> dict[str, datetime]:
        try:
            with self._path.open(encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, AttributeError) as error:
            # Losing this list can only repeat an alert, never lose user data.
            logger.warning("Campaign alert history is unreadable: %s", type(error).__name__)
            return {}
        if not isinstance(data, dict):
            return {}
        valid = {}
        for key, value in data.items():
            if not isinstance(value, str):
                continue
            try:
                end = isoparse(value)
            except (ValueError, OverflowError):
                continue
            if end.utcoffset() is not None:
                valid[key] = end
        return valid

    def _save(self) -> None:
        try:
            json_save(self._path, {cid: ends.isoformat() for cid, ends in self._alerted.items()})
        except OSError as error:
            logger.warning("Failed to save campaign alert history: %s", type(error).__name__)

    def _notifiers(self) -> dict[str, TelegramNotifier | DiscordNotifier]:
        return NotificationTargets.enabled(self._twitch, "campaign_ending")

    def schedule(self) -> None:
        """Start at most one delivery task without blocking game selection."""
        if (
            (self._task is None or self._task.done())
            and self._twitch.settings.notification_events.get("campaign_ending") is True
        ):
            self._task = asyncio.create_task(self._deliver())

    async def stop(self) -> None:
        """Cancel and drain pending delivery before discarding account state."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _deliver(self) -> None:
        try:
            await self.check()
        except Exception as error:
            logger.warning("Campaign ending alert failed: %s", type(error).__name__)

    def _key(self, campaign_id: str) -> str:
        return f"{self._twitch._auth_state.user_id}:{campaign_id}"

    def due(self, now: datetime | None = None) -> list[tuple[DropsCampaign, int]]:
        """Return unannounced active campaigns and their wanted queue drop counts."""
        now = now or datetime.now(UTC)
        wanted = set(self._twitch.wanted_games)
        benefits = self._twitch.settings.mining_benefits
        due: list[tuple[DropsCampaign, int]] = []
        for campaign in self._twitch.inventory:
            if (
                campaign.game not in wanted
                or not campaign.active
                or campaign.ends_at > now + self.WINDOW
                or self._key(campaign.id) in self._alerted
                or not campaign.can_earn_within(now + MINING_LOOKAHEAD)
            ):
                continue
            restricted = CrossGameRewards.restriction(self._twitch.settings, campaign.game.name)
            allowed = benefits if restricted is None else restricted
            targets = campaign.drops if restricted is None else campaign.mining_targets
            count = sum(1 for _ in StreamSelector.iter_wanted_drop_benefits(targets, allowed, now))
            if count:
                due.append((campaign, count))
        return due

    async def check(self) -> None:
        """Alert about due campaigns; delivery failures are retried on the next check."""
        notifiers = self._notifiers()
        twitch = self._twitch
        if not notifiers or twitch._changing_auth or not twitch.is_mining_time() or not twitch._auth_state.logged_in:
            return
        now = datetime.now(UTC)
        expired = [cid for cid, ends_at in self._alerted.items() if ends_at <= now]
        for campaign_id in expired:
            del self._alerted[campaign_id]
        changed = bool(expired)
        due = self.due(now)
        user_id = twitch._auth_state.user_id

        async def send(provider: str, campaign: DropsCampaign, count: int) -> None:
            nonlocal changed
            if (
                twitch._changing_auth
                or not twitch.is_mining_time()
                or not twitch._auth_state.logged_in
                or twitch._auth_state.user_id != user_id
            ):
                return
            notifier = self._notifiers().get(provider)
            if notifier is None:
                return
            key = self._key(campaign.id)
            try:
                accepted = await notifier.notify_campaign_ending(campaign, drops_left=count)
            except Exception as error:
                logger.warning("Campaign ending alert delivery failed: %s", type(error).__name__)
                return
            if accepted:
                self._alerted[key] = campaign.ends_at
                changed = True

        try:
            # Each accepted send is remembered even if account replacement cancels
            # another provider before it finishes.
            await asyncio.gather(*(send(provider, campaign, count) for campaign, count in due for provider in notifiers))
        finally:
            if changed:
                self._save()
