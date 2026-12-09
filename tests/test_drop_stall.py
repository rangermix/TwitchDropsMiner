"""A drop channel without authenticated progress for STALL_SECONDS is held out and switched away from."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.config import State
from src.exceptions import GQLException
from src.models import RewardCampaign
from src.services.message_handlers import MessageHandlerService
from src.services.watch_service import (
    STALL_COOLDOWN_SECONDS,
    STALL_MEMORY_SECONDS,
    STALL_SECONDS,
    WatchService,
)
from src.utils.async_helpers import AwaitableValue


GAME = "Game"


def drop_channel(cid, *, broadcast=None):
    channel = MagicMock()
    channel.id = cid
    channel.name = f"channel{cid}"
    channel.online = True
    channel.banned = False
    channel.broadcast_id = broadcast or cid * 100
    channel._watch_current.return_value = True

    async def send_watch():
        return True

    channel.send_watch = send_watch
    return channel


def mining(*, others=1):
    """A watched drop channel, `others` more live channels for the same wanted campaign, and the service."""
    campaign = MagicMock()
    campaign.game = GAME
    campaign.can_earn.return_value = True
    campaign.can_progress_on.return_value = True
    campaign.first_drop.name = "Reward"
    drop = MagicMock()
    drop.can_earn.return_value = True
    channels = [drop_channel(cid) for cid in range(1, others + 2)]
    selected = AwaitableValue()
    selected.set(channels[0])
    twitch = SimpleNamespace(
        is_mining_time=lambda: True,
        watching_channel=selected,
        gui=MagicMock(),
        _drops={"drop": drop},
        _inventory_service=SimpleNamespace(get_active_campaign=lambda watched, **kw: campaign),
        inventory=[campaign],
        wanted_games=[GAME],
        channels={channel.id: channel for channel in channels},
        print=MagicMock(),
        change_state=MagicMock(),
        is_manual_mode=lambda: False,
        _manual_target_game=None,
    )
    service = WatchService(twitch)
    twitch._watch_service = service
    return service, twitch, channels


async def run_loop(service, twitch, reading, *, until, pick=None):
    """Run the watch loop on a settable clock until `until` seconds; reading(now) gives CurrentDrop's answer.

    pick(), when given, runs on every state change in place of the CHANNEL_SWITCH branch."""
    clock = [0.0]
    switches = []

    def change_state(state):
        switches.append((clock[0], state))
        if pick is not None:
            pick()

    async def gql_request(operation):
        answer = reading(clock[0])
        if isinstance(answer, BaseException):
            raise answer
        return {"data": {"currentUser": {"dropCurrentSession": answer}}}

    async def advance(delay):
        clock[0] += delay
        if clock[0] >= until:
            raise asyncio.CancelledError

    twitch.gql_request = gql_request
    twitch.change_state.side_effect = change_state
    with (
        patch("src.services.watch_service.monotonic", side_effect=lambda: clock[0]),
        patch.object(service, "watch_sleep", side_effect=advance),
        pytest.raises(asyncio.CancelledError),
    ):
        await service.watch_loop()
    return switches, clock


def session(minutes, drop_id="drop"):
    return {"dropID": drop_id, "currentMinutesWatched": minutes}


@pytest.mark.asyncio
async def test_steady_progress_never_switches():
    service, twitch, _ = mining()
    switches, _ = await run_loop(service, twitch, lambda now: session(int(now // 60)), until=3 * STALL_SECONDS)
    assert switches == []
    twitch.print.assert_not_called()


@pytest.mark.asyncio
async def test_ten_minutes_without_progress_switches_once_and_holds_the_channel(caplog):
    service, twitch, (stalled, other) = mining()
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        switches, clock = await run_loop(service, twitch, lambda now: session(5), until=2.5 * STALL_SECONDS)
    assert [state for _, state in switches] == [State.CHANNEL_SWITCH]
    assert STALL_SECONDS <= switches[0][0] <= STALL_SECONDS + 20
    twitch.print.assert_called_once()
    line = twitch.print.call_args.args[0]
    assert "channel1" in line and "Reward" in line
    with patch("src.services.watch_service.monotonic", side_effect=lambda: clock[0]):
        assert not service.can_watch(stalled) and service.can_watch(other)
        # should_switch sees the held channel as one drops cannot use
        twitch.watching_channel.set(stalled)
        twitch._channel_service = MagicMock()
        assert service.should_switch(other)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [GQLException("down"), TimeoutError()])
async def test_failing_progress_reads_never_switch(failure):
    service, twitch, _ = mining()
    switches, _ = await run_loop(service, twitch, lambda now: failure, until=3 * STALL_SECONDS)
    assert switches == []


@pytest.mark.asyncio
async def test_reads_that_stopped_answering_never_switch():
    # Twitch answered for the first minutes only: no answer in the last STALL_SECONDS / 2, so no switch
    service, twitch, _ = mining()
    switches, _ = await run_loop(
        service, twitch, lambda now: session(5) if now < 120 else GQLException("down"), until=3 * STALL_SECONDS,
    )
    assert switches == []


@pytest.mark.asyncio
async def test_the_local_estimate_is_no_progress():
    # Twitch answers without a drop session, so Solution 2 bumps the estimate every minute
    service, twitch, _ = mining()
    campaign = twitch.inventory[0]
    switches, _ = await run_loop(service, twitch, lambda now: None, until=1.5 * STALL_SECONDS)
    assert campaign.bump_minutes.call_count >= 9
    assert [state for _, state in switches] == [State.CHANNEL_SWITCH]


@pytest.mark.asyncio
async def test_without_another_channel_it_keeps_watching_and_logs_once_per_stall(caplog):
    service, twitch, (only,) = mining(others=0)
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        switches, _ = await run_loop(service, twitch, lambda now: session(5), until=3.2 * STALL_SECONDS)
    assert switches == []
    twitch.print.assert_not_called()
    lines = [r.getMessage() for r in caplog.records if "no other channel" in r.getMessage()]
    assert len(lines) == 3
    assert "channel1" in lines[0] and "Reward" in lines[0]
    assert service.can_watch(only)


@pytest.mark.asyncio
async def test_a_channel_for_another_campaign_is_no_alternative():
    # a stall must not move drop mining to another game (Manual Mode would end); only a channel that can
    # progress a campaign the stalled channel progresses counts
    service, twitch, (watched, other) = mining(others=1)
    other_campaign = MagicMock(game="Other game")
    other_campaign.can_earn.side_effect = lambda channel: channel is other
    other_campaign.can_progress_on.side_effect = lambda channel: channel is other
    twitch.inventory[0].can_earn.side_effect = lambda channel: channel is watched
    twitch.inventory.append(other_campaign)
    twitch.wanted_games.append("Other game")
    switches, _ = await run_loop(service, twitch, lambda now: session(5), until=1.2 * STALL_SECONDS)
    assert switches == [] and service.can_watch(watched)


def failing_until(end, answer, *, start=0):
    """CurrentDrop fails from start until end seconds, and gives answer(now) otherwise."""
    return lambda now: GQLException("down") if start <= now < end else answer(now)


@pytest.mark.asyncio
async def test_an_outage_restarts_the_stall_clock():
    # reads fail from 70 to 640 s: the 10 minutes start again with the first answer after the outage
    service, twitch, _ = mining()
    switches, _ = await run_loop(
        service, twitch, failing_until(640, lambda now: session(5), start=70), until=2.5 * STALL_SECONDS,
    )
    assert [state for _, state in switches] == [State.CHANNEL_SWITCH]
    assert switches[0][0] >= 640 + STALL_SECONDS


@pytest.mark.asyncio
async def test_progress_after_an_outage_never_switches():
    # Twitch resumes at the minutes it reported before the outage, then counts on
    service, twitch, _ = mining()
    switches, _ = await run_loop(
        service, twitch,
        failing_until(640, lambda now: session(5 + max(0, int(now - 640) // 60)), start=70),
        until=3 * STALL_SECONDS,
    )
    assert switches == []


@pytest.mark.asyncio
async def test_the_first_answer_starts_the_stall_clock():
    service, twitch, _ = mining()
    switches, _ = await run_loop(
        service, twitch, failing_until(580, lambda now: session(5)), until=2.5 * STALL_SECONDS,
    )
    assert [state for _, state in switches] == [State.CHANNEL_SWITCH]
    assert switches[0][0] >= 580 + STALL_SECONDS


@pytest.mark.asyncio
async def test_a_slow_drop_start_is_progress():
    # CurrentDrop has no session for the first minutes, then the drop starts at 0 minutes
    service, twitch, _ = mining()
    switches, _ = await run_loop(
        service, twitch, lambda now: None if now < 500 else session(0), until=500 + STALL_SECONDS - 10,
    )
    assert switches == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", ["reward", "none"])
async def test_null_answers_without_a_campaign_current_drop_reports_are_no_reads(fallback):
    # the reward progress query fails, so the loop asks CurrentDrop, which never reports a reward campaign
    service, twitch, _ = mining()
    reward = MagicMock(spec=RewardCampaign)
    reward.game, reward.progress_revision = GAME, 0
    reward.can_earn.return_value = reward.can_progress_on.return_value = True
    if fallback == "reward":
        twitch.inventory = [reward]
    else:
        twitch.inventory.append(reward)
    twitch._inventory_service = SimpleNamespace(
        get_active_campaign=lambda watched, **kw: reward if fallback == "reward" else None,
        refresh_reward_progress=AsyncMock(return_value=False),
    )
    switches, _ = await run_loop(service, twitch, lambda now: None, until=2 * STALL_SECONDS)
    assert switches == []
    twitch._inventory_service.refresh_reward_progress.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("same_game", [False, True])
async def test_manual_mode_keeps_its_game(same_game):
    # channel 2 is in another category but can progress the same (special) campaign
    service, twitch, channels = mining(others=2 if same_game else 1)
    for channel, game in zip(channels, [GAME, "Other", GAME], strict=False):
        channel.game = game
    twitch.is_manual_mode, twitch._manual_target_game = lambda: True, GAME
    switches, clock = await run_loop(service, twitch, lambda now: session(5), until=1.2 * STALL_SECONDS)
    with patch("src.services.watch_service.monotonic", side_effect=lambda: clock[0]):
        # the predicate the Manual Mode branch of CHANNEL_SWITCH uses to stay in Manual Mode
        manual = [c for c in channels if c.game == twitch._manual_target_game and service.can_watch(c)]
    if same_game:
        assert [state for _, state in switches] == [State.CHANNEL_SWITCH] and manual == [channels[2]]
    else:
        assert switches == [] and manual == [channels[0]]


@pytest.mark.asyncio
@pytest.mark.parametrize(("others", "expected"), [(1, 2), (2, 4)])
async def test_flat_progress_everywhere_switches_once_per_channel_per_memory(others, expected):
    # Bound: TDM leaves each channel at most once per STALL_MEMORY_SECONDS, so in 4 hours at most twice.
    # 2 channels: at 10 min and after 2 h 10 min; 3 channels: at 10 and 20 min, then again after 2 h.
    service, twitch, channels = mining(others=others)
    left = []

    def pick():
        left.append(twitch.watching_channel.get_with_default(None))
        # the CHANNEL_SWITCH branch: the first channel drops can use
        twitch.watching_channel.set(next(c for c in channels if service.can_watch(c)))

    switches, _ = await run_loop(service, twitch, lambda now: session(5), until=4 * 3600, pick=pick)
    assert len(switches) == expected
    for channel in channels:
        times = [at for (at, _), gone in zip(switches, left, strict=True) if gone is channel]
        assert len(times) <= 2
        assert all(later - earlier >= STALL_MEMORY_SECONDS for earlier, later in zip(times, times[1:], strict=False))


class Clock:
    def __init__(self):
        self.now = 0.0
        self._patch = patch("src.services.watch_service.monotonic", side_effect=lambda: self.now)

    def __enter__(self):
        self._patch.start()
        return self

    def __exit__(self, *exc):
        self._patch.stop()


def test_a_new_drop_or_a_claim_counts_as_progress():
    service, twitch, (channel, _) = mining()
    stall = service.stall
    with Clock() as clock:
        stall.track(channel)
        stall.reading(channel, "drop", 5)
        clock.now = 250
        stall.reading(channel)
        clock.now = 500
        stall.reading(channel, "next", 0)  # a different drop started reporting
        clock.now = 750
        stall.reading(channel)
        clock.now = 1000
        stall.reading(channel, "next", 0)
        assert not stall.stalled()
        clock.now = 1100
        assert stall.stalled()
        stall.claimed(channel)
        clock.now = 1300
        stall.reading(channel)
        clock.now = 1600
        stall.reading(channel, "next", 0)
        assert not stall.stalled()
        clock.now = 1700
        assert stall.stalled()


def test_a_reading_without_a_drop_or_a_lower_value_is_no_progress():
    service, _, (channel, _) = mining()
    stall = service.stall
    with Clock() as clock:
        stall.track(channel)
        stall.reading(channel, "drop", 5)
        clock.now = 300
        stall.reading(channel, "drop", 4)  # Twitch corrected the value downward
        clock.now = 550
        stall.reading(channel)  # an answer without a drop session
        clock.now = STALL_SECONDS
        assert stall.stalled()


def test_a_downward_correction_and_return_is_no_progress():
    service, _, (channel, _) = mining()
    stall = service.stall
    with Clock() as clock:
        stall.track(channel)
        stall.reading(channel, "drop", 5)
        clock.now = 200
        stall.reading(channel, "drop", 4)
        clock.now = 400
        stall.reading(channel, "drop", 5)
        clock.now = STALL_SECONDS
        assert stall.stalled()


@pytest.mark.parametrize("change", ["channel", "broadcast"])
def test_a_channel_or_broadcast_change_restarts_the_clock(change):
    service, _, (channel, other) = mining()
    stall = service.stall
    with Clock() as clock:
        stall.track(channel)
        stall.reading(channel, "drop", 5)
        clock.now = 500
        if change == "broadcast":
            channel.broadcast_id += 1
            watched = channel
        else:
            watched = other
        stall.track(watched)
        # a late reading for the old channel or broadcast does not count for the new one
        stall.reading(channel if change == "channel" else SimpleNamespace(id=1, broadcast_id=100), "drop", 5)
        stall.reading(watched, "drop", 5)
        clock.now = 800
        stall.reading(watched, "drop", 5)
        assert not stall.stalled()
        clock.now = 1100
        assert stall.stalled()
        stall.track(None)  # nothing watched for drops, outside mining time for example
        assert not stall.stalled()


def test_the_cooldown_holds_the_channel_out_for_thirty_minutes():
    service, twitch, (stalled, other) = mining()
    with Clock() as clock:
        service.stall.hold(stalled.id)
        assert not service.can_watch(stalled) and service.held_out(stalled)
        assert service.can_watch(other) and not service.held_out(other)
        # the alternative going offline gives the held channel back to drop mining
        other.online = False
        assert service.can_watch(stalled) and not service.held_out(stalled)
        other.online = True
        clock.now = STALL_COOLDOWN_SECONDS - 1
        assert not service.can_watch(stalled)
        clock.now = STALL_COOLDOWN_SECONDS
        assert service.can_watch(stalled) and not service.held_out(stalled)


def test_two_held_channels_without_another_keep_drop_mining_going():
    service, _, (first, second) = mining()
    with Clock():
        service.stall.hold(first.id)
        service.stall.hold(second.id)
        assert service.can_watch(first) and service.can_watch(second)


@pytest.mark.asyncio
async def test_websocket_progress_and_claims_count_for_the_watched_channel():
    service, twitch, (channel, _) = mining()
    websocket = MessageHandlerService(twitch)
    drop = twitch._drops["drop"]
    drop.claim_requires_account_link = True  # the claim is deferred, no claim request is sent
    drop.is_claimed = False

    def progress(minutes):
        return {"type": "drop-progress", "data": {
            "drop_id": "drop", "current_progress_min": minutes, "required_progress_min": 60,
        }}

    with Clock() as clock:
        service.stall.track(channel)
        await websocket.process_drops(1, progress(5))
        clock.now = 400
        await websocket.process_drops(1, progress(6))
        drop.update_minutes.assert_called_with(6)
        clock.now = 650
        await websocket.process_drops(1, progress(6))
        clock.now = 900
        await websocket.process_drops(1, progress(6))
        assert not service.stall.stalled()
        clock.now = 1000
        assert service.stall.stalled()
        await websocket.process_drops(1, {"type": "drop-claim", "data": {
            "drop_id": "drop", "drop_instance_id": "claim",
        }})
        drop.defer_claim.assert_called_once_with("claim")
        assert not service.stall.stalled()
        clock.now = 1150
        await websocket.process_drops(1, progress(6))
        clock.now = 1300
        await websocket.process_drops(1, progress(6))
        clock.now = 1600
        assert service.stall.stalled()


@pytest.mark.asyncio
async def test_websocket_progress_for_a_drop_the_channel_cannot_earn_is_no_read():
    # the message is account-wide: progress credited to a watch elsewhere tells nothing about this channel
    # (a reward-only channel would otherwise stall on someone else's drop)
    service, twitch, (channel, _) = mining()
    websocket = MessageHandlerService(twitch)
    drop = twitch._drops["drop"]
    drop.can_earn.return_value = False

    with Clock() as clock:
        service.stall.track(channel)
        for minute in range(10):
            clock.now = minute * 60
            await websocket.process_drops(1, {"type": "drop-progress", "data": {
                "drop_id": "drop", "current_progress_min": minute, "required_progress_min": 60,
            }})
        clock.now = STALL_SECONDS
        assert not service.stall.stalled()
