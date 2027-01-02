"""Conservative failover for a regular drop with repeated, unchanged Twitch readings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.config import WATCH_INTERVAL, State
from src.config.reward_priority import CrossGameRewards
from src.models import RewardCampaign


if TYPE_CHECKING:
    from src.core.client import Twitch
    from src.models import Channel, TimedDrop


@dataclass
class _Trial:
    source: tuple[int, int]
    replacement: tuple[int, int]
    failures: int = 0


class DropStall:
    """Only an accepted CurrentDrop poll can trigger a switch. Never change eligibility."""

    STALL_SECONDS = 10 * 60
    MAX_GAP = WATCH_INTERVAL.total_seconds() * 2
    RETRY_AFTER = 30 * 60
    FAILED_WATCHES = 3

    def __init__(self, twitch: Twitch) -> None:
        self._twitch = twitch
        self._sample: tuple[TimedDrop, int, int, int] | None = None
        self._since = self._last = 0.0
        # A trial only defers a return to that broadcast for this particular drop.
        self._target: tuple[str, str] | None = None
        self._until: dict[tuple[int, int], float] = {}
        self._trial: _Trial | None = None

    def interrupt(self) -> None:
        """An unsuccessful watch or unreliable reading breaks the continuous interval."""
        self._sample = None

    def channel_changed(self, channel: Channel) -> None:
        self.interrupt()
        if self._trial is not None and self._trial.replacement[0] != channel.id:
            self._trial = None

    def clear(self) -> None:
        self.interrupt()
        self._target = None
        self._until.clear()
        self._trial = None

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
            and (not CrossGameRewards.active(self._twitch.settings) or drop in drop.campaign.mining_targets)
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

    def _active_drop(self) -> TimedDrop | None:
        if self._target is None:
            return None
        campaign_id, drop_id = self._target
        drop = self._twitch._drops.get(drop_id)
        if drop is None or drop.campaign.id != campaign_id or not self._wanted(drop):
            return None
        return drop

    def _settled(self, channel: Channel) -> bool:
        twitch = self._twitch
        return (
            twitch._state is State.CHANNEL_SWITCH and not twitch._state_change.is_set()
            and not twitch._changing_auth and not twitch.is_manual_mode()
            and twitch._channel_service.picked_channel_id != channel.id
        )

    def watch_result(self, channel: Channel, succeeded: bool, now: float) -> Channel | None:
        """Undo a trial once if the live replacement cannot deliver watches."""
        trial = self._trial
        if trial is None:
            return None
        stream = channel._stream
        if (
            stream is None or trial.replacement != (channel.id, stream.broadcast_id)
            or now >= self._until.get(trial.source, 0)
        ):
            self._trial = None
            return None
        trial.failures = 0 if succeeded else trial.failures + 1
        if trial.failures < self.FAILED_WATCHES:
            return None

        self._trial = None
        del self._until[trial.source]
        source = self._twitch.channels.get(trial.source[0])
        drop = self._active_drop()
        if (
            source is None or source._stream is None or source._stream.broadcast_id != trial.source[1]
            or drop is None or not self._eligible(drop, source) or not self._eligible(drop, channel)
            or not self._settled(channel)
        ):
            return None
        self._until[trial.replacement] = now + self.RETRY_AFTER
        return source

    def defer_return(self, candidate: Channel, current: Channel, now: float) -> bool:
        """Do not immediately undo the trial on an ACL/follow update or rediscovery."""
        if not self._cooling(candidate, now) or self._active_drop() is None:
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
        if not self._settled(channel):
            return None
        channels = twitch._channel_service
        candidates = channels.order_for_selection(
            other for other in twitch.channels.values()
            if other.id != channel.id and not self._cooling(other, now) and self._eligible(drop, other)
        )
        # Switching for a flat event must not abandon a parallel reward on this stream.
        active = channels.mineable_drops(channel)
        for other in candidates:
            if other._stream is not None and active <= channels.mineable_drops(other):
                self._trial = _Trial((channel.id, stream.broadcast_id), (other.id, other._stream.broadcast_id))
                self._until = {key: end for key, end in self._until.items() if end > now}
                self._until[self._trial.source] = now + self.RETRY_AFTER
                self.interrupt()
                return other
        return None
