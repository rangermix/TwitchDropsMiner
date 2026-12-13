"""A stall switch needs fresh, unchanged Twitch progress for the same live drop."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config import State
from src.exceptions import GQLException
from src.models.channel import Channel, Stream
from src.models.game import Game
from tests.test_reward_campaigns import _build, _data, _drop, _group
from tests.test_session_lifecycle import miner
from tests.test_stale_progress import make_campaign


GAME = {"id": "1", "name": "Game"}


def _channel(client, channel_id, *, viewers=100, acl=False):
    channel = Channel(client, id=channel_id, login=f"channel{channel_id}", acl_based=acl)
    channel._stream = Stream(channel, id=channel_id, game=GAME, viewers=viewers, title="Live")
    client.channels[channel_id] = channel
    return channel


@pytest.fixture
def mining(tmp_path, monkeypatch):
    client = miner(tmp_path, monkeypatch)
    client.settings.mining_benefits = {"DIRECT_ENTITLEMENT": True}
    client._auth_state.user_id = 42
    client._auth_state._logged_in.set()
    client._state = State.CHANNEL_SWITCH
    client._inventory_loaded = True
    campaign = make_campaign(client)
    client.inventory.append(campaign)
    client.wanted_games.append(campaign.game)
    client._campaigns[campaign.id] = campaign
    client._drops.update(campaign.timed_drops)
    source = _channel(client, 1)
    client.watch(source)
    client.gui.channels.get_selection.return_value = None
    return client, source, campaign


def _reply(drop):
    return {"data": {"currentUser": {"dropCurrentSession": drop}}}


def _session(minutes=10, *, drop_id="drop"):
    return _reply({"dropID": drop_id, "currentMinutesWatched": minutes})


async def _run(
    client, monkeypatch, *, until=630, reading=lambda _: _session(),
    watch_ok=lambda _: True, tick=None, before_reply=None,
):
    """Run the actual watch loop against a clock and a fabricated Twitch reply."""
    now = 0.0
    polls, switches = [], []
    original_watch = client.watch

    async def send_watch(_channel):
        return watch_ok(now)

    async def gql_request(operation):
        channel_id = int(operation["variables"]["channelID"])
        polls.append((now, channel_id))
        if before_reply is not None:
            await before_reply(now)
        return reading(now)

    def record_watch(channel, **kwargs):
        switches.append((now, channel.id))
        original_watch(channel, **kwargs)

    async def sleep(delay):
        nonlocal now
        now += delay
        if now >= until:
            raise asyncio.CancelledError
        if tick is not None:
            await tick(now)

    monkeypatch.setattr("src.services.watch_service.monotonic", lambda: now)
    monkeypatch.setattr(Channel, "send_watch", send_watch)
    monkeypatch.setattr(Channel, "check_online", MagicMock())
    monkeypatch.setattr(client, "gql_request", AsyncMock(side_effect=gql_request))
    monkeypatch.setattr(client, "watch", record_watch)
    monkeypatch.setattr(client._watch_service, "watch_sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await client._watch_service.watch_loop()
    return polls, switches


@pytest.mark.asyncio
async def test_flat_confirmed_progress_switches_at_ten_minutes_to_best_same_drop_channel(
    mining, monkeypatch,
):
    client, source, campaign = mining
    _channel(client, 2, viewers=10)
    preferred = _channel(client, 3, viewers=20)
    unrelated = _channel(client, 4, viewers=1000, acl=True)
    disabled = _channel(client, 5, viewers=2000, acl=True)
    disabled._stream.drops_enabled = False
    banned = _channel(client, 6, viewers=2000, acl=True)
    banned._banned = True
    offline = _channel(client, 7, viewers=2000, acl=True)
    offline._stream = None

    # The high-ranked channel can mine another campaign of the same game, not this drop.
    campaign.allowed_channels = [channel for channel in client.channels.values() if channel != unrelated]
    other = make_campaign(client, campaign_id="other")
    other.allowed_channels = [unrelated]
    client.inventory.append(other)
    client._campaigns[other.id] = other
    assert client.can_watch(unrelated) and not campaign.timed_drops["drop"].can_earn(unrelated)

    polls, switches = await _run(client, monkeypatch)

    assert polls == [(when, source.id) for when in range(20, 621, 60)]
    assert switches == [(620, preferred.id)]
    assert client.watching_channel.get_with_default(None) is preferred


@pytest.mark.asyncio
@pytest.mark.parametrize("obstacle", ["no-alternative", "manual", "picked", "pending-update"])
async def test_stall_does_not_override_channel_eligibility_or_selection(mining, monkeypatch, obstacle):
    client, source, campaign = mining
    _channel(client, 2)
    if obstacle == "no-alternative":
        campaign.allowed_channels = [source]
    elif obstacle == "manual":
        client.enter_manual_mode(source)
    elif obstacle == "picked":
        client._channel_service.record_watch(source, picked=True)
        assert not client.is_manual_mode()
    else:
        client.request_inventory_refresh()

    _, switches = await _run(client, monkeypatch)
    assert not switches
    assert client.watching_channel.get_with_default(None) is source


@pytest.mark.asyncio
@pytest.mark.parametrize("breaks_evidence", [
    "null", "null-user", "query-error", "unknown-drop", "malformed", "stale",
    "watch-error", "advanced", "corrected", "broadcast",
])
async def test_progress_changes_or_gaps_restart_the_stall_clock(
    mining, monkeypatch, breaks_evidence,
):
    client, source, campaign = mining
    _channel(client, 2)

    def reading(when):
        if when >= 320:
            if breaks_evidence == "advanced":
                return _session(11)
            if breaks_evidence == "corrected":
                return _session(9)
        if when != 320:
            return _session()
        if breaks_evidence == "null":
            return _reply(None)
        if breaks_evidence == "null-user":
            return {"data": {"currentUser": None}}
        if breaks_evidence == "query-error":
            raise GQLException("synthetic error")
        if breaks_evidence == "unknown-drop":
            return _session(drop_id="unknown")
        if breaks_evidence == "malformed":
            return _session("10")
        if breaks_evidence == "stale":
            # A websocket-like observation of this drop arrives while CurrentDrop waits.
            campaign.timed_drops["drop"].update_minutes(11)
        return _session()

    async def update_broadcast(when):
        if breaks_evidence == "broadcast" and when == 320:
            source._stream = Stream(source, id=99, game=GAME, viewers=100, title="New live stream")

    polls, switches = await _run(
        client, monkeypatch, reading=reading,
        watch_ok=lambda when: breaks_evidence != "watch-error" or when != 310,
        tick=update_broadcast,
    )

    assert all(channel_id == source.id for _, channel_id in polls)
    assert not switches
    assert client.watching_channel.get_with_default(None) is source


@pytest.mark.asyncio
async def test_stall_retry_avoids_immediate_return_but_normal_offline_fallback_still_works(
    mining, monkeypatch,
):
    client, source, _ = mining
    source.acl_based = True
    alternative = _channel(client, 2)
    assert client._channel_service.get_selection_priority(source) < (
        client._channel_service.get_selection_priority(alternative)
    )

    async def check_rank_after_switch(when):
        if when == 630:
            assert client.watching_channel.get_with_default(None) is alternative
            assert not client.should_switch(source)

    _, switches = await _run(client, monkeypatch, until=1300, tick=check_rank_after_switch)

    assert switches == [(620, alternative.id)]
    assert client.can_watch(source)  # A stalled channel remains eligible.
    alternative._stream = None
    assert client.should_switch(source)  # Offline failover must not be suppressed.


@pytest.mark.asyncio
async def test_websocket_progress_between_polls_restarts_an_otherwise_flat_series(mining, monkeypatch):
    client, source, campaign = mining
    _channel(client, 2)

    async def intervening_events(when):
        if when == 330:
            # A credit and subsequent correction both arrive between CurrentDrop polls.
            for minutes in (11, 10):
                await client._message_handler_service.process_drops(42, {
                    "type": "drop-progress",
                    "data": {
                        "drop_id": "drop",
                        "current_progress_min": minutes,
                        "required_progress_min": 60,
                    },
                })
                assert campaign.timed_drops["drop"].real_current_minutes == minutes

    polls, switches = await _run(client, monkeypatch, tick=intervening_events)

    assert polls == [(when, source.id) for when in range(20, 621, 60)]
    assert not switches


@pytest.mark.asyncio
async def test_inflight_poll_cannot_update_old_selection_after_a_round_trip(mining, monkeypatch):
    client, source, campaign = mining
    alternative = _channel(client, 2)

    async def round_trip(when):
        if when == 620:
            client.watch(alternative)
            client.watch(source)

    _, switches = await _run(
        client, monkeypatch, before_reply=round_trip,
        reading=lambda when: _session(11 if when == 620 else 10),
    )

    # Same channel object and broadcast again, but the poll belongs to an earlier selection.
    assert switches == [(620, alternative.id), (620, source.id)]
    assert campaign.timed_drops["drop"].real_current_minutes == 10



def _flat_series(client, channel, drop, *, start=0):
    observe = client._watch_service.stall.alternative
    for elapsed in (*range(0, 600, 60), 599):
        assert observe(channel, drop, drop.real_current_minutes, start + elapsed) is None
    return observe(channel, drop, drop.real_current_minutes, start + 600)


def test_stall_clock_needs_ten_continuous_minutes_not_ten_polls(mining):
    client, source, campaign = mining
    target = _channel(client, 2)
    drop = campaign.timed_drops["drop"]
    assert client._watch_service.stall.alternative(source, drop, 10, 0) is None
    # Simulate a suspended host. The first reading after a gap starts from zero.
    assert _flat_series(client, source, drop, start=3600) is target
    assert drop.real_current_minutes == 10 and drop.extra_current_minutes == 0
    assert drop._uncredited_until is None and drop._cutoff_at is None


@pytest.mark.parametrize("stop", ["expired", "new-broadcast", "another-drop", "stop-watching"])
def test_delayed_return_is_limited_to_one_drop_broadcast_and_watch_session(mining, stop):
    client, source, campaign = mining
    source.acl_based = True
    target = _channel(client, 2)
    assert _flat_series(client, source, campaign.timed_drops["drop"]) is target
    client.watch(target)
    policy = client._watch_service.stall
    assert policy.defer_return(source, target, 2399)
    if stop == "expired":
        assert not policy.defer_return(source, target, 2400)
        return
    if stop == "new-broadcast":
        source._stream = Stream(source, id=99, game=GAME, viewers=100, title="New stream")
    elif stop == "another-drop":
        # Source now offers another wanted campaign not available on the trial channel.
        new_campaign = make_campaign(client, campaign_id="exclusive")
        new_campaign.allowed_channels = [source]
        client.inventory.append(new_campaign)
    else:
        client.stop_watching()
        client.watch(target)
    assert not policy.defer_return(source, target, 2399)


@pytest.mark.parametrize("reason", ["ignored", "held", "finished", "unwanted", "open-reward"])
def test_stall_does_not_redirect_for_ineligible_or_separately_managed_drops(mining, reason):
    client, source, campaign = mining
    _channel(client, 2)
    drop = campaign.timed_drops["drop"]
    if reason == "ignored":
        client.settings.drop_name_blacklist = ["drop"]
    elif reason == "held":
        drop._uncredited_until = datetime.now(UTC) + timedelta(hours=1)
    elif reason == "finished":
        drop.update_minutes(drop.required_minutes)
    elif reason == "unwanted":
        client.settings.mining_benefits = {"DIRECT_ENTITLEMENT": False}
    else:
        client.settings.mining_benefits = {"UNKNOWN": True}
        reward = _build(twitch=client, data=_data([_group(categories=(GAME,))]))
        drop = _drop(reward)
        assert drop.can_earn(source)
    assert _flat_series(client, source, drop) is None


def test_event_stall_does_not_leave_a_concurrent_open_reward_behind(mining):
    client, source, campaign = mining
    client.settings.mining_benefits = {"DIRECT_ENTITLEMENT": True, "UNKNOWN": True}
    reward = _build(twitch=client, data=_data([_group(categories=(GAME,))]))
    client.inventory.append(reward)
    campaign.game = Game({"id": "509663", "name": "Special Events"})
    client.wanted_games.append(campaign.game)
    other = _channel(client, 2)
    other._stream = Stream(other, id=2, game={"id": "3", "name": "Other"}, viewers=80, title="Live")
    campaign.allowed_channels = [source, other]
    drop = campaign.timed_drops["drop"]
    assert drop.can_earn(other) and reward.can_earn(source) and not reward.can_earn(other)
    assert _flat_series(client, source, drop) is None
    # The next valid poll can retry as soon as a suitable channel appears.
    both = _channel(client, 3)
    campaign.allowed_channels.append(both)
    assert client._watch_service.stall.alternative(source, drop, 10, 660) is both


@pytest.mark.asyncio
async def test_unusable_live_replacement_returns_to_source_and_is_not_retried_immediately(mining, monkeypatch):
    client, source, _ = mining
    source.acl_based = True
    target = _channel(client, 2)

    def watch_ok(_):
        return client.watching_channel.get_with_default(None) is not target

    _, switches = await _run(client, monkeypatch, until=1400, watch_ok=watch_ok)
    assert switches == [(620, target.id), (650, source.id)]
    assert client.watching_channel.get_with_default(None) is source
    assert client._watch_service.last_watch_success[:2] == (source.id, source._stream.broadcast_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "transient", "pending", "picked", "banned", "restarted", "new-selection", "round-trip",
])
async def test_failed_trial_respects_recovery_and_selection_guards(mining, monkeypatch, case):
    client, source, _ = mining
    source.acl_based = True
    target = _channel(client, 2)

    async def update(when):
        if when != 640:
            return
        if case == "pending":
            client.request_inventory_refresh()
        elif case == "picked":
            client._channel_service.record_watch(target, picked=True)
            client.watch(target, update_status=False)
        elif case == "banned":
            source._banned = True
        elif case == "restarted":
            source._stream = Stream(source, id=99, game=GAME, viewers=100, title="New live stream")
        elif case in ("new-selection", "round-trip"):
            client.watch(_channel(client, 3))
            if case == "round-trip":
                client.watch(target)

    def watch_ok(when):
        return when < 620 or case == "transient" and when == 640

    _, switches = await _run(client, monkeypatch, until=680, watch_ok=watch_ok, tick=update)
    assert switches[0] == (620, target.id)
    assert not any(channel_id == source.id for _, channel_id in switches)
    if case == "transient":
        assert not client.should_switch(source)
    if case == "pending":
        assert client.should_switch(source)  # Let normal selection rank it again.
