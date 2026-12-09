"""A drop channel without authenticated progress for STALL_SECONDS is held out and switched away from."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.config import State
from src.exceptions import GQLException
from src.services.message_handlers import MessageHandlerService
from src.services.watch_service import STALL_COOLDOWN_SECONDS, STALL_SECONDS, WatchService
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
    )
    service = WatchService(twitch)
    twitch._watch_service = service
    return service, twitch, channels


async def run_loop(service, twitch, reading, *, until):
    """Run the watch loop on a settable clock until `until` seconds; reading(now) gives CurrentDrop's answer."""
    clock = [0.0]
    switches = []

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
    twitch.change_state.side_effect = lambda state: switches.append((clock[0], state))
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
        clock.now = 500
        stall.reading(channel, "next", 0)  # a different drop started reporting
        clock.now = 1000
        stall.reading(channel, "next", 0)
        assert not stall.stalled()
        clock.now = 1100
        assert stall.stalled()
        stall.claimed(channel)
        clock.now = 1650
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
        clock.now = 900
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
        clock.now = 1300
        await websocket.process_drops(1, progress(6))
        clock.now = 1600
        assert service.stall.stalled()


@pytest.mark.asyncio
async def test_websocket_progress_for_a_drop_the_channel_cannot_earn_is_only_a_read():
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
        assert service.stall.stalled()
