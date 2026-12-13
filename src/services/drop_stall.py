"""Conservative failover for a regular drop with repeated, unchanged Twitch readings."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.config import WATCH_INTERVAL, State
from src.models import RewardCampaign


if TYPE_CHECKING:
    from src.core.client import Twitch
    from src.models import Channel, TimedDrop


class DropStall:
    """Only an accepted CurrentDrop poll can trigger a switch. Never change eligibility."""

    STALL_SECONDS = 10 * 60
    MAX_GAP = WATCH_INTERVAL.total_seconds() * 2
    RETRY_AFTER = 30 * 60

    def __init__(self, twitch: Twitch) -> None:
        self._twitch = twitch
        self._sample: tuple[TimedDrop, int, int, int] | None = None
        self._since = self._last = 0.0
        # A trial only defers a return to that broadcast for this particular drop.
        self._target: tuple[str, str] | None = None
        self._until: dict[tuple[int, int], float] = {}

    def interrupt(self) -> None:
        """An unsuccessful watch or unreliable reading breaks the continuous interval."""
        self._sample = None

    def clear(self) -> None:
        self.interrupt()
        self._target = None
        self._until.clear()

    @staticmethod
    def _eligible(drop: TimedDrop, channel: Channel) -> bool:
        return (
            channel.online and not channel.banned
            and drop.campaign.can_progress_on(channel) and drop.can_earn(channel)
        )

    def _wanted(self, drop: TimedDrop) -> bool:
        return (
            not isinstance(drop.campaign, RewardCampaign)
            and drop.campaign.game in self._twitch.wanted_games
            and drop.real_current_minutes < drop.required_minutes
            and drop.campaign.has_wanted_unclaimed_benefits(self._twitch.settings.mining_benefits)
        )

    def websocket(self, channel: Channel, drop: TimedDrop, minutes: int | None) -> None:
        """A claim, another active drop, or a correction can invalidate a flat poll series."""
        if self._sample is None or not self._eligible(drop, channel):
            return
        if drop is not self._sample[0] or minutes != self._sample[3]:
            self.interrupt()

    def _cooling(self, channel: Channel, now: float) -> bool:
        stream = channel._stream
        return stream is not None and now < self._until.get((channel.id, stream.broadcast_id), 0)

    def defer_return(self, candidate: Channel, current: Channel, now: float) -> bool:
        """Do not immediately undo the trial on an ACL/follow update or rediscovery."""
        if self._target is None or not self._cooling(candidate, now):
            return False
        campaign_id, drop_id = self._target
        drop = self._twitch._drops.get(drop_id)
        if drop is None or drop.campaign.id != campaign_id or not self._wanted(drop):
            return False
        # A newly available drop exclusive to the old channel must still be ranked.
        channels = self._twitch._channel_service
        offered = channels.mineable_drops(candidate)
        return self._target in offered and offered <= channels.mineable_drops(current)

    def alternative(self, channel: Channel, drop: TimedDrop, minutes: int, now: float) -> Channel | None:
        """Return an eligible replacement synchronously, without queuing a generic re-rank."""
        twitch = self._twitch
        stream = channel._stream
        if (
            stream is None or minutes != drop.real_current_minutes
            or not self._eligible(drop, channel) or not self._wanted(drop)
            or twitch.is_manual_mode() or twitch._channel_service.picked_channel_id == channel.id
        ):
            self.clear()
            return None

        target = (drop.campaign.id, drop.id)
        if target != self._target:
            self.clear()
            self._target = target
        sample = (drop, channel.id, stream.broadcast_id, minutes)
        if self._sample != sample or now - self._last > self.MAX_GAP:
            self._since = now
        self._sample = sample
        self._last = now
        if now - self._since < self.STALL_SECONDS:
            return None

        # Only act while normal selection is settled. A queued click, settings
        # recalculation, inventory load, or shutdown owns the next decision.
        if twitch._state is not State.CHANNEL_SWITCH or twitch._state_change.is_set() or twitch._changing_auth:
            return None
        channels = twitch._channel_service
        candidates = channels.order_for_selection(
            other for other in twitch.channels.values()
            if other.id != channel.id and not self._cooling(other, now) and self._eligible(drop, other)
        )
        # Switching for a flat event must not abandon a parallel reward on this stream.
        active = channels.mineable_drops(channel)
        for other in candidates:
            if active <= channels.mineable_drops(other):
                self._until = {key: end for key, end in self._until.items() if end > now}
                self._until[channel.id, stream.broadcast_id] = now + self.RETRY_AFTER
                self.interrupt()
                return other
        return None
