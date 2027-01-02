"""Schedule periodic inventory reads and local campaign window updates."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from src.config import CALL
from src.utils import task_wrapper


if TYPE_CHECKING:
    from src.core.client import Twitch


logger = logging.getLogger("TwitchDrops")


class MaintenanceService:
    """
    Service responsible for periodic maintenance tasks.

    Handles:
    - Configured inventory reloads
    - Campaign-triggered game list updates
    - Task scheduling based on time triggers
    """

    def __init__(self, twitch: Twitch) -> None:
        """
        Initialize the maintenance service.

        Args:
            twitch: The Twitch client instance
        """
        self._twitch = twitch

    @task_wrapper(critical=True)
    async def run_maintenance_task(self, retry_after: timedelta | None = None) -> None:
        """
        Queue game updates at known boundaries without moving the inventory deadline.
        Fetching inventory replaces the triggers and restarts this task.
        """
        now = datetime.now(UTC)
        interval = retry_after or timedelta(minutes=self._twitch.settings.minimum_refresh_interval_minutes)
        next_period = now + interval

        triggers = self._twitch._mnt_triggers
        while True:
            now = datetime.now(UTC)
            if now >= next_period:
                break
            # Consume only elapsed events. Early wakes leave the next boundary
            # intact, and a delayed wake needs only one policy recalculation.
            if triggers and triggers[0] <= now:
                while triggers and triggers[0] <= now:
                    triggers.popleft()
                self._twitch.request_games_update()
                continue
            next_trigger = min(next_period, triggers[0]) if triggers else next_period
            trigger_type = "Reload" if next_trigger == next_period else "Games update"
            logger.log(
                CALL,
                (
                    "Maintenance task waiting until: "
                    f"{next_trigger.astimezone().strftime('%X')} ({trigger_type})"
                ),
            )

            await asyncio.sleep((next_trigger - now).total_seconds())

        logger.log(CALL, "Maintenance task requests a reload")
        self._twitch.request_inventory_refresh()
