"""Two channels at a time (watch_slots 2): idle watching in side mode next to drop mining."""

import asyncio
import functools
import json
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import src.services.idle_watch as idle_mod
from src.config import (
    BASE_TOPICS,
    MAX_CHANNELS,
    MAX_WEBSOCKETS,
    TOPICS_PER_CHANNEL,
    WS_TOPICS_LIMIT,
    State,
)
from src.core.client import Twitch
from src.exceptions import GQLException, MinerException
from src.models.channel import Channel
from src.services.message_handlers import MessageHandlerService
from src.services.points_events import PointsEvents
from src.utils.async_helpers import AwaitableValue
from src.websocket.pool import WebsocketPool
from tests.test_idle_points import POINTS_OPTIONS, mine, mined_campaign
from tests.test_idle_watch import client_stub, fake, loop_service, run_service
from tests.test_playlist_watch import _make_channel, _playlist, _Transport
from tests.test_session_lifecycle import miner
from tests.test_watched_channel_recovery import OFFLINE, _channel, _reloading_miner, _run


def chan(cid, login, *, drops=False):
    c = fake(cid, cid * 10, login=login)
    c.name, c.drops_enabled = login.upper(), drops
    c._stream = object()
    c.send_watch = AsyncMock(return_value=True)
    c._watch_current = MagicMock(return_value=True)
    c.check_online = MagicMock()
    # the side mode drops check: a drops channel lists a campaign
    c.fetch_drop_campaigns = AsyncMock(return_value=[{"id": "camp"}] if drops else [])
    return c


def side_service(live, *, drop=None, mining=True):
    """A loop_service with watch_slots 2 while drop mining watches drop (None: nothing yet)."""
    svc, tw = loop_service(live, mining=mining, idle=tuple(c.login for c in live))
    tw.settings.watch_slots = 2
    tw._changing_auth = False
    tw._state = State.CHANNEL_SWITCH
    tw._watching = drop
    return svc, tw


async def settle(seconds=0.15):
    await asyncio.sleep(seconds)


async def stopped(svc):
    await asyncio.gather(svc.stop(), return_exceptions=True)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(idle_mod, "SIDE_WATCH_SECONDS", 0.005)
    monkeypatch.setattr(idle_mod, "IDLE_TICK_SECONDS", 0.01)


# --- side mode watches in its own slot ---


@pytest.mark.asyncio
async def test_side_mode_watches_its_pick_in_the_second_slot_and_leaves_the_drop_watch_alone(caplog):
    a, drop = chan(1, "a"), chan(9, "d", drops=True)
    svc, tw = side_service([a], drop=drop)
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
    assert svc.active and svc.mode == "side"
    assert svc.side_channel is a and svc.watched is a
    assert a.send_watch.await_count >= 2
    assert all(c.kwargs == {"side": True} for c in a.send_watch.await_args_list)
    # the drop watch, its channel list entry, drop panel and status bar are untouched
    tw.watch.assert_not_called()
    tw.stop_watching.assert_not_called()
    tw.change_state.assert_not_called()
    tw.gui.channels.set_watching.assert_not_called()
    tw.gui.clear_drop.assert_not_called()
    tw.gui.status.update.assert_not_called()
    assert tw._watching is drop
    assert "Idle watching started in the second slot" in caplog.text
    await stopped(svc)
    assert svc.side_channel is None and svc._side_task is None
    tw.stop_watching.assert_not_called()


@pytest.mark.asyncio
async def test_drop_usable_drop_channel_and_mined_campaign_channels_are_never_side_picks():
    drop, usable, enabled, ok = chan(1, "d"), chan(2, "u"), chan(3, "e", drops=True), chan(4, "ok")
    svc, tw = side_service([drop, usable, enabled, ok], drop=drop)
    mine(tw, "camp")  # enabled's stream lists it
    tw.can_watch.side_effect = lambda c: c is usable
    tw.settings.follow_raids = True
    svc.enter(side=True)
    await settle()
    assert svc.side_channel is ok
    for channel in (drop, usable, enabled):
        assert not svc.side_candidate(channel)
        assert not svc.may_act(channel, "follow_raids"), channel.login
        channel.send_watch.assert_not_called()
    assert svc.may_act(ok, "follow_raids")
    # without a candidate nothing is side watched, and the drop watch stays
    tw.can_watch.side_effect = lambda c: c in (usable, ok)
    svc.poke()
    await settle()
    assert svc.side_channel is None and svc.watched is None
    tw.stop_watching.assert_not_called()
    assert tw._watching is drop
    await stopped(svc)


def test_may_act_is_unchanged_in_main_mode():
    # the drop channel rule is side mode only: in main mode the watched channel is the idle pick
    a = chan(1, "a", drops=True)
    svc, tw = side_service([a], drop=a)
    tw.settings.follow_raids = True
    svc._task = MagicMock(done=lambda: False)
    assert svc.may_act(a, "follow_raids")
    svc.mode = "side"
    assert not svc.may_act(a, "follow_raids")


# --- the side watcher ---


def stop_offline(channel, tw):
    channel.online = False


def stop_banned(channel, tw):
    channel.banned = True


def stop_mining(channel, tw):
    tw.is_mining_time.side_effect = lambda: False


def stop_drops(channel, tw):
    tw.can_watch.side_effect = lambda c: c is channel


@pytest.mark.asyncio
@pytest.mark.parametrize("end", [stop_offline, stop_banned, stop_mining, stop_drops])
async def test_side_watcher_stops_on_offline_ban_end_of_mining_time_or_drops(end):
    a = chan(1, "a")
    svc, tw = side_service([a])
    svc.poke = MagicMock()
    await svc._read_side_drops([a])
    svc._side_start(a)
    await settle()
    task = svc._side_task
    calls = a.send_watch.await_count
    assert calls >= 2 and not task.done()
    end(a, tw)
    await settle()
    assert task.done() and not task.cancelled()
    assert svc.side_channel is None and svc._side_task is None
    svc.poke.assert_called()  # the loop picks again
    await settle()
    assert a.send_watch.await_count <= calls + 1


@pytest.mark.asyncio
async def test_a_failed_side_watch_of_the_current_stream_rechecks_the_channel():
    a = chan(1, "a")
    a.send_watch.return_value = False
    svc, _ = side_service([a])
    await svc._read_side_drops([a])
    svc._side_start(a)
    await settle()
    a.check_online.assert_called()
    assert all(c.kwargs == {"side": True} for c in a._watch_current.call_args_list)
    svc._side_stop()


@pytest.mark.asyncio
async def test_switching_the_side_channel_stops_the_old_watcher_first():
    a, b = chan(1, "a"), chan(2, "b")
    svc, tw = side_service([a, b])
    await svc._read_side_drops([a, b])
    svc._side_start(a)
    await settle()
    old = svc._side_task
    svc._side_start(b)
    await settle()
    assert old.cancelled()
    assert svc.side_channel is b and not svc._side_task.done()
    count = a.send_watch.await_count
    await settle()
    assert a.send_watch.await_count == count
    svc._side_stop()
    await settle()
    assert svc.side_channel is None


@pytest.mark.asyncio
async def test_side_watch_requests_go_through_the_channel_only_while_it_is_the_side_channel():
    transport = _Transport()
    channel = _make_channel(transport)
    segment = "https://video.example/live/0.ts"
    transport.add("GET", "https://video.example/live/playlist.m3u8", body=_playlist(segment))
    transport.add("HEAD", segment)
    tw = channel._twitch
    tw.idle_watch = SimpleNamespace(side_channel=None)
    # the drop watch: unchanged, and the side flag refuses the drop channel
    assert channel._watch_current(channel._stream)
    tw.idle_watch.side_channel = channel
    assert not channel._watch_current(channel._stream, side=True)
    # the second slot: another channel is the drop watch
    tw.watching_channel = AwaitableValue()
    tw.watching_channel.set(SimpleNamespace(id=999))
    assert not channel._watch_current(channel._stream)
    assert channel._watch_current(channel._stream, side=True)
    assert await channel._send_watch_playlist(side=True) is True
    assert transport.heads == [segment]
    assert await channel._send_watch_playlist() is False
    tw.idle_watch.side_channel = None
    assert not channel._watch_current(channel._stream, side=True)


# --- transitions ---


@pytest.mark.asyncio
async def test_entering_main_mode_stops_the_side_watcher_before_the_client_watches():
    a, drop = chan(1, "a"), chan(9, "d", drops=True)
    svc, tw = side_service([a], drop=drop)
    svc.enter(side=True)
    await settle()
    side_task = svc._side_task
    assert svc.side_channel is a
    order = []

    def watch(channel, update_status=True):
        order.append((channel, svc.side_channel, side_task.done() or side_task.cancelling()))
        tw._watching = channel

    tw.watch.side_effect = watch
    tw._watching = None  # CHANNEL_SWITCH found nothing: idle entry
    svc.enter()
    await settle()
    assert svc.mode == "main" and svc.active
    assert order and order[0] == (a, None, True)
    tw.gui.clear_drop.assert_called_once()
    await stopped(svc)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["slots", "paused", "logout", "auth"])
async def test_side_loop_ends_when_side_mode_may_no_longer_run(change):
    a = chan(1, "a")
    svc, tw = side_service([a])
    svc.enter(side=True)
    await settle()
    assert svc.side_channel is a
    if change == "slots":
        tw.settings.watch_slots = 1
    elif change == "paused":
        svc.points_paused = True
    elif change == "logout":
        tw.logged_in_user_id = lambda: None
    else:
        tw._changing_auth = True
    svc.poke()
    await settle()
    assert not svc.active
    assert svc.side_channel is None and svc._side_task is None
    tw.stop_watching.assert_not_called()


@pytest.mark.asyncio
async def test_side_mode_never_hands_the_drop_channel_over():
    a, drop = chan(1, "a"), chan(9, "d", drops=True)
    svc, tw = side_service([a, drop], drop=drop)
    tw.can_watch.side_effect = lambda c: c is drop
    svc.enter(side=True)
    await settle()
    assert svc.active and svc.side_channel is a
    tw.change_state.assert_not_called()
    await stopped(svc)


@pytest.mark.asyncio
async def test_visit_clock_pauses_across_mode_switches(monkeypatch):
    # 60 s of a visit in main mode, a switch to side mode that takes 600 s to start, 40 s more in
    # side mode, a switch back that takes 600 s: the visit has run 100 s
    now = [1000.0]
    monkeypatch.setattr(idle_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))
    a, b, drop = chan(1, "a"), chan(2, "b"), chan(9, "d", drops=True)
    svc, tw = side_service([a, b])
    svc.enter()
    await settle()
    assert (svc.visit.channel_id, svc.visit.started) == (1, 1000.0)
    assert tw._watching is a
    now[0] = 1060.0
    tw._watching = drop  # drops took over the client's watch
    svc.enter(side=True)
    now[0] = 1660.0
    await settle()
    assert svc.mode == "side" and svc.side_channel is a
    assert svc.visit.channel_id == 1 and now[0] - svc.visit.started == 60.0
    now[0] = 1700.0
    tw._watching = None
    svc.enter()
    now[0] = 2300.0
    await settle()
    assert svc.mode == "main" and tw._watching is a
    assert svc.visit.channel_id == 1 and now[0] - svc.visit.started == 100.0
    assert 10 not in svc.visited
    await stopped(svc)


def side_client(*, mode="side", active=True, allowed=True):
    client = client_stub(flag=False)
    client._state = State.CHANNEL_SWITCH
    client.idle_watch.mode = mode
    client.idle_watch.active = active
    client.idle_watch.side_allowed.return_value = allowed
    return client


@pytest.mark.parametrize("state", [State.INVENTORY_FETCH, State.CHANNEL_SWITCH])
def test_side_mode_keeps_running_across_drop_states(state):
    client = side_client()
    client.change_state(state)
    client.idle_watch.stop.assert_not_called()
    client.stop_watching.assert_not_called()
    client.idle_watch.enter.assert_called_once_with(side=True)


def test_leaving_main_mode_starts_side_mode_after_the_stop():
    client = side_client(mode="main")
    calls = []
    client.idle_watch.stop.side_effect = lambda **kw: calls.append(("stop", kw))
    client.idle_watch.enter.side_effect = lambda **kw: calls.append(("enter", kw))
    client.change_state(State.CHANNEL_SWITCH)
    assert calls == [("stop", {"keep_events": False}), ("enter", {"side": True})]


def test_inventory_fetch_keeps_a_main_loop_events_and_never_starts_side_mode():
    # GAMES_UPDATE pauses side mode seconds later: a start would only churn the watch and the chat
    client = side_client(mode="main")
    client.idle_watch.stop.side_effect = lambda **kw: setattr(client.idle_watch, "active", False)
    client.change_state(State.INVENTORY_FETCH)
    client.idle_watch.stop.assert_called_once_with(keep_events=True)
    client.idle_watch.enter.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["idle", "minable", "pick"])
async def test_failed_refresh_resumes_idle_watching_with_its_events(tmp_path, monkeypatch, case):
    # two failed refreshes in a row: the second must still know that idle watching ran before the first
    client, tracked = _reloading_miner(tmp_path, monkeypatch, discovered=[], stream_status=[])
    client.watching_channel.clear()
    client._state, client._idle_watch_allowed = State.IDLE, True
    client._inventory_refresh_pending = True
    client.fetch_inventory = AsyncMock(side_effect=GQLException("502: Bad Gateway"))
    client.gui.has_channel_selection.return_value = case == "pick"
    if case == "minable":
        client.channels[tracked.id] = tracked
    idle = client.idle_watch = MagicMock(active=True, mode="main")
    idle.allowed.return_value, idle.side_allowed.return_value = True, False
    original_wait, waits = client._state_change.wait, []

    async def wait():
        if not client._state_change.is_set():
            waits.append(([call.kwargs["keep_events"] for call in idle.stop.call_args_list], client._state))
            if case == "idle" and len(waits) == 1:
                client._inventory_refresh_pending = True
                client._state_change.set()
            else:
                client.close()
        await original_wait()

    client._state_change.wait = wait
    await _run(client)
    if case == "idle":
        assert client.fetch_inventory.await_count == 2
        assert waits == [([True], State.IDLE), ([True, True], State.IDLE)]
        assert idle.enter.call_count == 2
    else:
        # a channel to mine or a dashboard pick takes over: the kept events end
        assert waits[0][0][:2] == [True, False]
        assert client.watching_channel.get_with_default(None) is (tracked if case == "minable" else None)


@pytest.mark.asyncio
async def test_a_refresh_requested_during_a_reload_that_fails_keeps_the_events(tmp_path, monkeypatch):
    # the first fetch works, the second one starts from GAMES_UPDATE with the loop already down
    client, _ = _reloading_miner(tmp_path, monkeypatch, discovered=[], stream_status=[])
    client.watching_channel.clear()
    client._state, client._idle_watch_allowed = State.IDLE, True
    client._inventory_refresh_pending = True
    client.gui.has_channel_selection.return_value = False
    states = []

    async def fetch():
        states.append(client._state)
        if len(states) > 1:
            raise GQLException("502: Bad Gateway")
        client._inventory_refresh_pending = True

    client.fetch_inventory = fetch
    idle = client.idle_watch = MagicMock(active=True, mode="main")
    idle.allowed.return_value, idle.side_allowed.return_value = True, False
    original_wait = client._state_change.wait

    async def wait():
        if not client._state_change.is_set():
            keeps.append([call.kwargs["keep_events"] for call in idle.stop.call_args_list])
            client.close()
        await original_wait()

    keeps = []
    client._state_change.wait = wait
    await _run(client)
    assert states == [State.INVENTORY_FETCH] * 2
    assert keeps and all(keeps[0])


@pytest.mark.parametrize("state", [State.CHANNEL_SWITCH, State.IDLE, State.EXIT])
def test_side_mode_stops_when_it_may_not_run_or_on_exit(state):
    # not allowed: watch_slots 1, points paused, outside mining hours, logged out or an auth change
    client = side_client(allowed=state is State.EXIT)
    client.change_state(state)
    client.idle_watch.enter.assert_not_called()
    client.idle_watch.stop.assert_called_once()
    client.stop_watching.assert_not_called()


def test_entering_idle_with_idle_watching_leaves_side_mode_to_the_idle_step():
    client = side_client()
    client.change_state(State.IDLE, idle_watch=True)
    client.idle_watch.enter.assert_not_called()
    client.idle_watch.stop.assert_not_called()
    client._idle_watch_step()
    client.idle_watch.enter.assert_called_once_with()


@pytest.mark.parametrize("allowed", [True, False])
def test_a_settings_save_starts_or_stops_side_mode_while_drops_are_mined(allowed):
    client = side_client(active=not allowed, allowed=allowed)
    client.idle_channels_changed()
    assert client.idle_watch.enter.called is allowed
    assert client.idle_watch.stop.called is (not allowed)
    client._state_change.set.assert_not_called()


def test_a_drop_channel_going_online_is_watched_directly_in_side_mode():
    tw = MagicMock()
    tw.settings.idle_channels = ["c1"]
    tw.idle_watch.active = True
    tw.idle_watch.mode = "side"
    tw.watching_channel.get_with_default.return_value = SimpleNamespace(login="x")
    tw.can_watch.return_value = True
    tw.should_switch.return_value = True
    handler = MessageHandlerService(tw)
    drop = SimpleNamespace(login="d", name="D", display=MagicMock())
    handler.on_channel_update(drop, None, SimpleNamespace(drops_enabled=True))
    tw.watch.assert_called_once_with(drop)
    tw.change_state.assert_not_called()
    # a listed channel coming online still pokes the side loop
    tw.can_watch.return_value = False
    listed = SimpleNamespace(login="c1", name="C1", display=MagicMock())
    handler.on_channel_update(listed, None, SimpleNamespace(drops_enabled=False))
    tw.idle_watch.poke.assert_called_once()


# --- points actions on the side channel ---


@pytest.mark.asyncio
async def test_raids_moments_predictions_and_chat_act_on_the_side_channel_only_through_may_act():
    a, enabled, drop = chan(1, "a"), chan(3, "e", drops=True), chan(9, "d", drops=True)
    svc, tw = side_service([a, enabled, drop], drop=drop)
    mine(tw, "camp")  # enabled's stream lists it
    tw.channels = {c.id: c for c in (a, enabled, drop)}
    for key in ("follow_raids", "claim_moments", "predictions_enabled", "join_chat"):
        setattr(tw.settings, key, True)
    svc._chat = MagicMock()
    svc.enter(side=True)
    await settle()
    assert svc.side_channel is a
    svc._chat.follow.assert_called_with(a)
    assert svc.idle_watched(a.id) is a
    assert svc.idle_watched(drop.id) is None and svc.idle_watched(enabled.id) is None
    for setting in ("follow_raids", "claim_moments", "predictions_enabled", "join_chat", "claim_channel_points"):
        tw.settings.claim_channel_points = True
        assert svc.may_act(a, setting), setting
        assert not svc.may_act(enabled, setting) and not svc.may_act(drop, setting), setting
    # the raid topic is the side channel's only
    raid_topics = {str(t) for t in svc.events._wanted() if "raid" in str(t)}
    assert raid_topics == {"raid.1"}
    tw.gql_request.reset_mock()
    tw.gql_request.return_value = {"data": {"joinRaid": {"error": None}}}
    raid = {"type": "raid_update_v2", "raid": {"id": "r1", "target_login": "t"}}
    await svc.events.process_raid(drop.id, raid)
    await svc.events.process_raid(enabled.id, {**raid, "raid": {"id": "r2", "target_login": "t"}})
    assert tw.gql_request.await_count == 0
    await svc.events.process_raid(a.id, {**raid, "raid": {"id": "r3", "target_login": "t"}})
    assert [c.args[0]["operationName"] for c in tw.gql_request.await_args_list] == ["JoinRaid"]
    tw.gql_request.reset_mock()
    tw.gql_request.return_value = {"data": {"claimCommunityMoment": {"error": None}}}
    await svc.events.process_moment(str(enabled.id), {"type": "active", "data": {"moment_id": "m1"}})
    assert tw.gql_request.await_count == 0
    await svc.events.process_moment(str(a.id), {"type": "active", "data": {"moment_id": "m2"}})
    assert [c.args[0]["operationName"] for c in tw.gql_request.await_args_list] == ["CommunityMomentCallout_Claim"]
    await stopped(svc)


@pytest.mark.asyncio
async def test_points_tab_shows_the_side_slot_row():
    from src.services.points_history import PointsHistory
    from src.web.managers.points import PointsManager

    a, b = chan(1, "a"), chan(2, "b")
    twitch = SimpleNamespace(
        channels={1: a, 2: b}, settings=SimpleNamespace(idle_channels=["a", "b"]),
        idle_watch=SimpleNamespace(balances={}, points_paused=False, active=True, history=PointsHistory(),
                                   side_channel=b, side_idle=None,
                                   idle_watched=lambda channel_id: b if channel_id == 2 else None),
    )
    points = PointsManager(AsyncMock(), twitch, MagicMock())
    assert [row["side"] for row in points.get_state()["channels"]] == [False, True]
    # the second slot's channel that the loop no longer idle watches (drops can use it) gets no side label
    twitch.idle_watch.idle_watched = lambda _channel_id: None
    assert [(row["side"], row["watching"]) for row in points.get_state()["channels"]] == [(False, False)] * 2
    twitch.idle_watch.idle_watched = lambda channel_id: b if channel_id == 2 else None
    twitch.idle_watch.side_channel = None
    assert [row["side"] for row in points.get_state()["channels"]] == [False, False]


def test_the_status_line_and_drop_panel_stay_with_drop_mining():
    svc, tw = side_service([chan(1, "a")])
    svc.mode = "side"
    svc._show_status(chan(1, "a"))
    tw.gui.status.update.assert_not_called()


def test_side_allowed_needs_two_slots():
    svc, tw = side_service([chan(1, "a")])
    assert svc.side_allowed()
    tw.settings.watch_slots = 1
    assert not svc.side_allowed()
    assert svc.allowed()  # main mode is unaffected


def test_twitch_has_the_side_step():
    assert callable(Twitch._side_watch_step)


# --- side candidates need a broadcast without a campaign for a mined game (real Channels through track()) ---


def drops_answers(table):
    """GQL fake: GetStreamInfo for listed channels 1..n, AvailableDrops per channel from table (a list is
    used up call by call, "error" raises), an empty reply for anything else."""
    async def gql(ops):
        if isinstance(ops, list):
            return [{"data": {"user": {
                "id": str(cid), "login": f"c{cid}", "displayName": f"C{cid}",
                "stream": {"id": str(cid * 100), "viewersCount": 5},
                "broadcastSettings": {"game": {"id": "509658", "name": "Just Chatting"}, "title": "t"},
            }}} for cid in (int(op["variables"]["channel"][1:]) for op in ops)]
        if "channelID" not in ops["variables"]:  # not AvailableDrops
            return {"data": {}}
        answer = table[int(ops["variables"]["channelID"])]
        if isinstance(answer, list) and answer and answer[0] in ("error", None, "empty"):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
            answer = [] if answer == "empty" else answer
        if answer == "error":
            raise MinerException("secret body")
        return {"data": {"channel": {"viewerDropCampaigns": answer}}}
    return gql


def real_side_service(table, monkeypatch):
    monkeypatch.setattr(Channel, "send_watch", AsyncMock(return_value=True))
    svc, tw = run_service(idle=[f"c{cid}" for cid in table], gql=AsyncMock(side_effect=drops_answers(table)))
    tw.settings.watch_slots, tw._changing_auth, tw._state = 2, False, State.CHANNEL_SWITCH
    tw._campaigns = {}
    tw._watching = fake(9, 90, login="drop")
    return svc, tw


@pytest.mark.asyncio
@pytest.mark.parametrize("campaigns, side", [
    ([], True), (None, True),
    ([{"id": "recap"}], True),  # a Twitch-wide drop the inventory does not know
    ([{"id": "done"}], True),  # a mined game, but no drop left to earn
    ([{"id": "recap"}, {"id": "mined"}], False),  # drops_enabled stays False (another game), but it may take progress
])
async def test_a_side_candidate_needs_a_broadcast_without_a_campaign_for_a_mined_game(campaigns, side, monkeypatch):
    svc, tw = real_side_service({1: campaigns}, monkeypatch)
    mine(tw, "mined", "done")
    tw._campaigns["done"].can_earn.return_value = False
    svc.enter(side=True)
    await settle()
    channel = tw.channels[1]
    assert not channel.drops_enabled
    assert svc.side_candidate(channel) is side
    assert (svc.side_channel is channel) is side
    await stopped(svc)


def drops_reads(tw):
    return [c for c in tw.gql_request.await_args_list
            if isinstance(c.args[0], dict) and "channelID" in c.args[0]["variables"]]


def shifted_clock(monkeypatch):
    """idle_watch's clock, moved on by clock[0] seconds (the event loop keeps the real one)."""
    clock = [0.0]
    monkeypatch.setattr(idle_mod, "time", SimpleNamespace(
        time=time.time, monotonic=lambda: time.monotonic() + clock[0]))
    return clock


@pytest.mark.asyncio
async def test_a_failed_side_drops_read_waits_before_a_retry_and_warns_once_per_streak(monkeypatch, caplog):
    # track()'s own read fails, then the side reads fail twice, then answer; one tick per poke
    monkeypatch.setattr(idle_mod, "IDLE_TICK_SECONDS", 10)
    clock = shifted_clock(monkeypatch)
    svc, tw = real_side_service({1: ["error", "error", "error", "empty"]}, monkeypatch)
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        assert svc.side_channel is None and len(drops_reads(tw)) == 2
        for _ in range(3):  # inside the wait: no read
            svc.poke()
            await settle()
        assert len(drops_reads(tw)) == 2
        clock[0] += idle_mod.SIDE_DROPS_RETRY_SECONDS
        svc.poke()
        await settle()
        assert svc.side_channel is None and len(drops_reads(tw)) == 3
        clock[0] += idle_mod.SIDE_DROPS_RETRY_SECONDS
        svc.poke()
        await settle()
    assert svc.side_channel is tw.channels[1]
    warnings = [r.getMessage() for r in caplog.records if "second slot channels" in r.getMessage()]
    assert warnings == ["Drops check of second slot channels failed (MinerException), retrying"]
    assert "secret body" not in caplog.text
    assert len(drops_reads(tw)) == 4
    svc.poke()
    await settle()
    assert len(drops_reads(tw)) == 4  # answered: no read on later ticks
    await stopped(svc)


@pytest.mark.asyncio
async def test_a_side_drops_answer_is_read_again_after_the_refresh_time(monkeypatch):
    monkeypatch.setattr(idle_mod, "IDLE_TICK_SECONDS", 10)
    clock = shifted_clock(monkeypatch)
    table = {1: []}
    svc, tw = real_side_service(table, monkeypatch)
    mine(tw, "new-campaign")
    svc.enter(side=True)
    await settle()
    assert svc.side_channel is tw.channels[1] and len(drops_reads(tw)) == 1  # track()'s read serves side mode
    clock[0] += idle_mod.SIDE_DROPS_REFRESH_SECONDS - 1
    svc.poke()
    await settle()
    assert len(drops_reads(tw)) == 1
    table[1] = [{"id": "new-campaign"}]  # a campaign appears mid-broadcast
    clock[0] += 1
    svc.poke()
    await settle()
    assert len(drops_reads(tw)) == 2
    assert not svc.side_candidate(tw.channels[1]) and svc.side_channel is None
    await stopped(svc)


@pytest.mark.asyncio
async def test_a_new_listed_channel_is_read_once_before_it_can_be_a_side_pick(monkeypatch):
    svc, tw = real_side_service({1: [], 2: []}, monkeypatch)
    svc.enter(side=True)
    await settle()
    assert sorted(int(c.args[0]["variables"]["channelID"]) for c in drops_reads(tw)) == [1, 2]
    assert svc.side_channel is not None


def test_side_drops_answers_are_bounded():
    svc, _ = side_service([])
    for broadcast in range(1000, 1000 + idle_mod.SIDE_DROPS_KEPT + 5):
        svc._side_drops[broadcast] = ((), 0.0, ())
    a = chan(1, "a")
    asyncio.run(svc._read_side_drops([a]))
    assert len(svc._side_drops) == idle_mod.SIDE_DROPS_KEPT and a.broadcast_id in svc._side_drops


# --- only a campaign for a game TDM mines, with a drop left, keeps a stream from the second slot ---


GAME, OTHER = SimpleNamespace(name="G", is_special=lambda: False), SimpleNamespace(name="O", is_special=lambda: False)
SPECIAL = SimpleNamespace(name="Special Events", is_special=lambda: True)


def test_a_campaign_in_a_special_category_does_not_block():
    # a Twitch-wide drop such as Twitch Recap in a special category TDM mines counts on any stream, the
    # drop channel's too; a special campaign limited to channels is kept out by can_watch instead
    svc, _, a = listing({"c": mined_campaign(SPECIAL)}, wanted=(SPECIAL,))
    assert svc.side_candidate(a) and svc._side_reason(a) is None


def listing(campaigns, *, wanted=(GAME,)):
    """Live channel a in side mode whose stream lists campaigns "x" (unknown to TDM) and "c"; campaigns is the
    inventory, wanted the games TDM mines."""
    a = chan(1, "a")
    svc, tw = side_service([a])
    tw._campaigns, tw.wanted_games = campaigns, list(wanted)
    svc._store_side_drops(a, a.broadcast_id, [{"id": "x"}, {"id": "c"}], 0.0)
    return svc, tw, a


def test_a_campaign_for_an_unmined_game_does_not_block():
    svc, _, a = listing({"c": mined_campaign(OTHER)})
    assert svc.side_candidate(a) and svc._side_reason(a) is None


def test_an_unknown_campaign_does_not_block(caplog):
    # a Twitch-wide drop such as Twitch Recap is listed on every stream, but not in the inventory
    with caplog.at_level(logging.DEBUG, logger="TwitchDrops"):
        svc, _, a = listing({})
    assert svc.side_candidate(a) and svc._side_reason(a) is None
    assert second_slot_lines(caplog) == ["Second slot: A's stream lists 2 drops campaigns (ignored)"]


def test_a_campaign_for_a_mined_game_blocks(caplog):
    with caplog.at_level(logging.DEBUG, logger="TwitchDrops"):
        svc, tw, a = listing({"c": mined_campaign(GAME)})
    assert not svc.side_candidate(a) and svc._side_reason(a) == "campaign"
    tw._campaigns["c"].can_earn.assert_called_with(a, ignore_channel_status=True)
    assert second_slot_lines(caplog) == ["Second slot: A's stream lists 2 drops campaigns"]


def test_a_campaign_with_drops_left_blocks_until_they_are_claimed():
    svc, tw, a = listing({"c": mined_campaign(GAME)})
    assert not svc.side_candidate(a)
    tw._campaigns["c"].can_earn.return_value = False  # its last drop (a badge, say) is claimed
    assert svc.side_candidate(a) and svc._side_reason(a) is None


@pytest.mark.parametrize("campaigns, reason", [
    ({"c": mined_campaign(OTHER)}, None),  # a campaign for an unmined game
    ({}, None),  # ids the inventory does not know, such as Twitch Recap
    ({"c": mined_campaign(GAME)}, "campaign"),
])
def test_the_drops_flag_alone_does_not_keep_a_stream_from_the_second_slot(campaigns, reason):
    # track() sets the flag for any earnable inventory campaign, also one of another game or a special one
    svc, tw, a = listing(campaigns)
    a.drops_enabled = True
    assert svc._side_reason(a) == reason and svc.side_candidate(a) is (reason is None)
    tw.can_watch.side_effect = lambda c: c is a
    assert svc._side_reason(a) == "drops_usable" and not svc.side_candidate(a)


def test_a_channel_with_the_drops_flag_gets_a_drops_read():
    a = chan(1, "a", drops=True)  # its stream lists "camp", unknown to the inventory
    svc, _ = side_service([a])
    asyncio.run(svc._read_side_drops([a]))
    a.fetch_drop_campaigns.assert_awaited_once()
    assert svc.side_candidate(a)


def test_the_answer_follows_wanted_games():
    svc, tw, a = listing({"c": mined_campaign(GAME)}, wanted=())
    assert svc.side_candidate(a)
    tw.wanted_games.append(GAME)  # an inventory reload
    assert not svc.side_candidate(a) and svc._side_reason(a) == "campaign"
    tw.wanted_games.clear()
    assert svc.side_candidate(a) and svc._side_reason(a) is None
    a.fetch_drop_campaigns.assert_not_awaited()


# --- a channel reload with two slots: side mode pauses, and drop channels leave room for the listed ones ---


@pytest.mark.parametrize("state", sorted(idle_mod.SIDE_PAUSE_STATES, key=str))
def test_side_mode_may_not_run_while_drop_mining_reloads_its_channels(state):
    svc, tw = side_service([chan(1, "a")])
    assert svc.side_allowed()
    tw._state = state
    assert not svc.side_allowed()


@pytest.mark.parametrize("slots, listed, room", [(1, 20, MAX_CHANNELS), (2, 0, MAX_CHANNELS - 1), (2, 20, 157)])
def test_drop_channel_room_leaves_the_listed_channels_and_event_topics_room(slots, listed, room):
    svc, tw = side_service([])
    tw.settings.watch_slots, tw.settings.idle_channels = slots, [f"l{i}" for i in range(listed)]
    assert svc.drop_channel_room() == room
    if slots == 2:
        # stream topics of drop and listed channels plus every event topic fit the pool
        used = BASE_TOPICS + TOPICS_PER_CHANNEL * (room + listed) + PointsEvents.most_topics(listed)
        assert used <= MAX_WEBSOCKETS * WS_TOPICS_LIMIT


LISTED = 20


def listed_user(login):
    cid = 500 + int(login[1:])
    return {"data": {"user": {
        "id": str(cid), "login": login, "displayName": login.upper(),
        "stream": {"id": str(cid * 10), "viewersCount": 5},
        "broadcastSettings": {"game": {"id": "509658", "name": "Just Chatting"}, "title": "t"},
    }}}


@pytest.mark.asyncio
async def test_a_channel_reload_with_two_slots_keeps_the_topic_limit_and_the_side_watch(tmp_path, monkeypatch, caplog):
    """198 directory channels, 20 listed channels with every event topic, the real WebsocketPool."""
    monkeypatch.setattr(Channel, "send_watch", AsyncMock(return_value=True))
    client, _watched = _reloading_miner(tmp_path, monkeypatch, discovered=[], stream_status=[])
    logins = [f"l{i}" for i in range(LISTED)]
    for key, value in {**POINTS_OPTIONS, "predictions_enabled": True, "claim_moments": True,
                       "follow_raids": True, "idle_channels": logins, "share_watch_streaks": False,
                       "watch_slots": 2}.items():
        setattr(client.settings, key, value)
    client.logged_in_user_id = lambda: 42
    client.websocket = WebsocketPool(client)
    client.websocket.start = AsyncMock()  # no connections; the pool still counts every topic
    client._channel_service.filter_banned_channels = AsyncMock(
        side_effect=lambda channels, retained_channels=(): list(channels),
    )
    client.get_live_streams = AsyncMock(side_effect=lambda game, **kw: [
        _channel(client, 1000 + i) for i in range(MAX_CHANNELS)
    ])
    sides_during_reload = []
    event_topics_during_reload = []
    fetch = client.get_live_streams.side_effect

    def directory(game, **kw):
        sides_during_reload.append(client.idle_watch.active)
        # CHANNELS_FETCH: the events kept through GAMES_UPDATE and CHANNELS_CLEANUP are gone
        event_topics_during_reload.append(len(event_topics()))
        return fetch(game, **kw)

    client.get_live_streams.side_effect = directory

    async def gql(ops):
        if isinstance(ops, list):
            # GetStreamInfo lookups of listed logins; batched points reads get an empty reply
            return [listed_user(op["variables"]["channel"]) if "channel" in op["variables"] else {"data": {}}
                    for op in ops]
        variables = ops.get("variables") or {}
        if "channelID" in variables and "query" not in ops:
            return {"data": {"channel": {"viewerDropCampaigns": []}}}
        if variables.get("channel") == "channel1":
            return OFFLINE
        return {"data": {}}

    client.gql_request = AsyncMock(side_effect=gql)
    selected = asyncio.Event()

    def watch(channel, *, update_status=True):
        client._watch_service.watch(channel, update_status=update_status)
        selected.set()

    client.watch = watch

    def topics():
        return sum(len(ws.topics) for ws in client.websocket.websockets)

    def event_topics():
        return [t for ws in client.websocket.websockets for t in ws.topics if "predictions" in t or "moments" in t]

    # side mode next to drop mining, before the hourly reload
    client._state = State.CHANNEL_SWITCH
    client.idle_watch.enter(side=True)
    for _ in range(100):
        await asyncio.sleep(0.01)
        if client.idle_watch.side_channel is not None and event_topics():
            break
    assert client.idle_watch.side_channel is not None
    assert len(event_topics()) == 1 + 2 * LISTED
    # the reload: side mode pauses and keeps its event topics until CHANNELS_FETCH needs the room
    client.change_state(State.GAMES_UPDATE)
    assert not client.idle_watch.active and client.idle_watch.side_channel is None
    assert len(event_topics()) == 1 + 2 * LISTED
    client.change_state(State.CHANNELS_CLEANUP)
    run = asyncio.create_task(client._run())
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        await asyncio.wait_for(selected.wait(), 2)
        for _ in range(100):
            await asyncio.sleep(0.01)
            if client.idle_watch.side_channel is not None and len(event_topics()) == 1 + 2 * LISTED:
                break
    try:
        assert sides_during_reload == [False]
        assert event_topics_during_reload == [0]
        assert not run.done()  # no MinerException ended the client
        drops = [c for c in client.channels.values() if c.login not in logins]
        assert len(drops) == client.idle_watch.drop_channel_room() == 157
        assert {c.login for c in client.channels.values()} >= set(logins)
        side = client.idle_watch.side_channel
        assert side is not None and side.login in logins
        assert topics() <= MAX_WEBSOCKETS * WS_TOPICS_LIMIT
        assert "topic" not in caplog.text.lower() and "skipped" not in caplog.text
    finally:
        client.close()
        await asyncio.gather(run, return_exceptions=True)
        client.idle_watch.stop()  # close() ended side mode already
        if client._watching_task is not None:
            client._watching_task.cancel()


# --- side watch identity: by channel id, a re-tracked object continues the same side watch ---


@pytest.mark.asyncio
async def test_a_re_tracked_object_of_the_side_channel_continues_the_same_side_watch(caplog):
    a, drop = chan(1, "a"), chan(9, "d", drops=True)
    svc, tw = side_service([a], drop=drop)
    svc.refresh_points = AsyncMock()
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        task = svc._side_task
        assert svc.side_channel is a and svc.refresh_points.await_count == 1
        svc._claimed.add("c1")
        svc._claim_failed, svc._claim_retries = True, idle_mod.CLAIM_RETRIES
        # a cleanup dropped the object and track() made a new one for the same login and broadcast
        a2 = chan(1, "a")
        svc.live_channels = lambda: [a2]
        svc.poke()
        await settle()
    assert svc.side_channel is a2 and svc.watched is a2
    assert svc._side_task is task and not task.done()
    assert a2.send_watch.await_count >= 1
    assert svc.refresh_points.await_count == 1
    assert svc._claimed == {"c1"} and svc._claim_failed and svc._claim_retries == idle_mod.CLAIM_RETRIES
    assert caplog.text.count("in the second slot") == 2  # the loop start and one side start
    assert "switched to" not in caplog.text
    await stopped(svc)


@pytest.mark.asyncio
async def test_a_reload_pause_resumes_the_same_side_watch_on_the_re_tracked_object(caplog):
    a, drop = chan(1, "a"), chan(9, "d", drops=True)
    svc, tw = side_service([a], drop=drop)
    svc.refresh_points = AsyncMock()
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        svc._claimed.add("c1")
        tw._state = State.CHANNELS_CLEANUP
        svc.stop()
        await settle()
        assert svc.side_channel is None
        a2 = chan(1, "a")
        svc.live_channels = lambda: [a2]
        svc.track = AsyncMock(return_value=[a2])
        tw._state = State.CHANNEL_SWITCH
        svc.enter(side=True)
        await settle()
    assert svc.side_channel is a2 and svc.watched is a2 and svc._claimed == {"c1"}
    assert svc.refresh_points.await_count == 1
    assert caplog.text.count("Idle watching A in the second slot") == 1
    assert "switched to" not in caplog.text
    await stopped(svc)


@pytest.mark.asyncio
async def test_a_stop_outside_a_reload_starts_the_side_watch_afresh(caplog):
    a = chan(1, "a")
    svc, tw = side_service([a], drop=chan(9, "d", drops=True))
    svc.refresh_points = AsyncMock()
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        svc._claimed.add("c1")
        svc.stop()  # state CHANNEL_SWITCH: not a reload pause
        svc.enter(side=True)
        await settle()
    assert svc.side_channel is a and svc._claimed == set()
    assert svc.refresh_points.await_count == 2
    assert caplog.text.count("Idle watching A in the second slot") == 2
    await stopped(svc)


def test_side_watch_checks_compare_the_drop_and_side_channels_by_id():
    channel = _make_channel(_Transport())
    twin = SimpleNamespace(id=channel.id)
    other = SimpleNamespace(id=channel.id + 1)
    stream = channel._stream
    tw = channel._twitch
    tw.idle_watch = SimpleNamespace(side_channel=twin)
    tw.watching_channel = SimpleNamespace(get_with_default=lambda d: other)
    assert channel._watch_current(stream, side=True)  # the side channel is a twin object of this one
    tw.watching_channel = SimpleNamespace(get_with_default=lambda d: SimpleNamespace(id=channel.id))
    assert not channel._watch_current(stream, side=True)  # a twin of this channel is the drop channel
    tw.idle_watch = SimpleNamespace(side_channel=other)
    tw.watching_channel = SimpleNamespace(get_with_default=lambda d: None)
    assert not channel._watch_current(stream, side=True)


# --- an auth change drains the side watcher too ---


@pytest.mark.asyncio
async def test_an_auth_change_drains_the_side_watcher_before_it_completes(tmp_path, monkeypatch):
    client = miner(tmp_path, monkeypatch)
    client.websocket.stop = AsyncMock()
    svc = client.idle_watch
    a = chan(1, "a")
    watching, cleaned = asyncio.Event(), asyncio.Event()

    async def send_watch(*, side=False):
        watching.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    a.send_watch = AsyncMock(side_effect=send_watch)
    client.is_mining_time = lambda: True
    svc.side_candidate = lambda channel: True
    svc._side_start(a)
    await watching.wait()
    side = svc._side_task
    async with client.authentication_change():
        assert side.done() and cleaned.is_set()
        calls = a.send_watch.await_count
        await asyncio.sleep(0.02)
        assert a.send_watch.await_count == calls
    assert svc._side_task is None and svc.side_channel is None


# --- the points history is saved when idle watching stops and at shutdown ---


@pytest.mark.asyncio
@pytest.mark.parametrize("side", [False, True])
async def test_stopping_idle_watching_saves_the_points_history(tmp_path, side):
    a = chan(1, "a")
    svc, tw = side_service([a], drop=chan(9, "d", drops=True) if side else None)
    svc.history = idle_mod.PointsHistory(tmp_path / "points_history.json")
    svc.enter(side=side)
    await settle()
    assert svc.history.account == 1
    svc.record_balance(a, 500)  # within the minute after the tick's save
    await stopped(svc)
    saved = json.loads((tmp_path / "points_history.json").read_text(encoding="utf-8"))
    assert saved["channels"]["1"]["samples"][-1][1] == 500


@pytest.mark.asyncio
async def test_shutdown_saves_the_points_history(tmp_path, monkeypatch):
    client = miner(tmp_path, monkeypatch)
    client.settings.idle_channels = ["a"]
    history = client.idle_watch.history
    history.use_account(7)
    history.sample(1, "a", 42)
    history._tried_at = history._monotonic()  # a tick just tried: the minute has not passed
    await client.shutdown()
    saved = json.loads((tmp_path / "points_history.json").read_text(encoding="utf-8"))
    assert saved["user_id"] == 7 and saved["channels"]["1"]["samples"][-1][1] == 42


# --- the inventory reload keeps the idle loop's events and chat ---


def reload_client(slots, *, campaign):
    """The real change_state, _side_watch_step and _idle_watch_step around a real loop on channel a.

    campaign: a's stream lists a drops campaign, so side mode may not pick it."""
    a = chan(1, "a", drops=campaign)
    a.drops_enabled = False  # drops cannot use it either way
    svc, tw = loop_service([a], idle=("a",))
    tw.settings.watch_slots = slots
    tw.settings.join_chat = True
    tw._changing_auth = False
    tw._state, tw._idle_watch_allowed = State.IDLE, True
    tw._state_change = MagicMock()
    tw.idle_watch = svc
    tw._watching = None
    for name in ("change_state", "_side_watch_step", "_idle_watch_step", "idle_channels_changed"):
        setattr(tw, name, functools.partial(getattr(Twitch, name), tw))
    tw.gui.points = MagicMock()
    tw.stop_watching = MagicMock(side_effect=lambda: setattr(tw, "_watching", None))
    svc._chat = MagicMock()
    svc.events = MagicMock()
    return svc, tw


async def main_loop(svc, tw):
    tw._idle_watch_step()
    await settle(0.05)
    assert svc.active and svc.mode == "main" and svc.watched is not None
    svc._chat.reset_mock()
    svc.events.reset_mock()


def ended(svc):
    left = svc._chat.leave.call_count
    none = sum(1 for c in svc._chat.follow.call_args_list if c.args and c.args[0] is None)
    return left, svc.events.clear.call_count, none


@pytest.mark.asyncio
@pytest.mark.parametrize("slots", [1, 2])
@pytest.mark.parametrize("campaign", [True, False])
@pytest.mark.parametrize("states", [
    (State.INVENTORY_FETCH, State.GAMES_UPDATE, State.CHANNELS_CLEANUP),
    # a refresh requested during the reload enters INVENTORY_FETCH again with the loop down
    (State.INVENTORY_FETCH, State.INVENTORY_FETCH, State.GAMES_UPDATE, State.CHANNELS_CLEANUP),
    (State.GAMES_UPDATE, State.INVENTORY_FETCH, State.GAMES_UPDATE, State.CHANNELS_CLEANUP),
])
async def test_reload_cycle_keeps_chat_and_topics(slots, campaign, states):
    svc, tw = reload_client(slots, campaign=campaign)
    await main_loop(svc, tw)
    for state in states:
        tw.change_state(state)
        await settle(0.05)
        assert not svc.active  # INVENTORY_FETCH never starts side mode
    tw.change_state(State.IDLE, idle_watch=True)
    tw._idle_watch_step()
    await settle(0.06)
    assert ended(svc) == (0, 0, 0)
    assert svc.active and svc.mode == "main" and svc._side_task is None
    await asyncio.gather(*svc.stop_all(), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("slots", [1, 2])
@pytest.mark.parametrize("exit_to", ["CHANNELS_FETCH", "CHANNEL_SWITCH", "IDLE", "EXIT", "auth", "pause"])
async def test_reload_exit_ends_the_kept_events(slots, exit_to):
    svc, tw = reload_client(slots, campaign=True)
    await main_loop(svc, tw)
    for state in (State.INVENTORY_FETCH, State.GAMES_UPDATE):
        tw.change_state(state)
        await settle(0.02)
    assert ended(svc)[:2] == (0, 0)
    if exit_to == "auth":
        await asyncio.gather(*svc.stop_all(), return_exceptions=True)
    elif exit_to == "pause":
        svc.set_points_paused(True)
    elif exit_to == "IDLE":
        tw.change_state(State.IDLE)
        tw._idle_watch_step()
    else:
        tw.change_state(getattr(State, exit_to))
    await settle(0.05)
    left, cleared, _ = ended(svc)
    assert left >= 1 and cleared >= 1
    assert not (svc.active and svc.mode == "main")
    await asyncio.gather(*svc.stop_all(), return_exceptions=True)


@pytest.mark.asyncio
async def test_switching_modes_keeps_events_and_chat():
    svc, tw = side_service([chan(1, "a")])
    svc._chat = MagicMock()
    svc.events = MagicMock()
    svc.enter()
    await settle()
    svc.enter(side=True)
    await settle()
    svc.enter()
    await settle()
    assert svc._chat.leave.call_count == 0 and svc.events.clear.call_count == 0
    await stopped(svc)
    assert svc._chat.leave.call_count == 1 and svc.events.clear.call_count == 1


# --- why the second slot watches nothing ---


def reason_service(channels, *, drop=None):
    """side_service over tracked listed channels: tracked_channels() and live_channels() follow their state."""
    svc, tw = side_service(channels, drop=drop)
    tw.channels = {c.id: c for c in channels}
    del svc.live_channels
    mine(tw, "camp")
    return svc, tw


def second_slot_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("Second slot")]


def points_lines(tw, key):
    return [c.kwargs for c in tw.gui.points.log.call_args_list if c.args == (key,)]


def seven_idle_channels():
    # the drops flag alone is no reason: an unread flag channel is not checked yet
    drop, usable, flag = chan(1, "drop"), chan(2, "usable"), chan(3, "flag", drops=True)
    c1, c2, u, f = chan(4, "c1"), chan(5, "c2"), chan(6, "u"), chan(7, "f")
    svc, tw = reason_service([drop, usable, flag, c1, c2, u, f], drop=drop)
    tw.can_watch.side_effect = lambda c: c is usable
    for c in (c1, c2):
        svc._side_drops[c.broadcast_id] = (("camp",), 0.0, ())
    svc._side_failed_at[f.broadcast_id] = 0.0
    return svc, tw, (drop, usable, flag, c1, c2, u, f)


def test_no_side_candidate_logs_once_per_change(caplog):
    svc, tw, (drop, usable, flag, c1, c2, u, f) = seven_idle_channels()
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc._note_side_idle(None)
        svc._note_side_idle(None)  # the same state: no new line
        summary = [line for line in second_slot_lines(caplog) if "watches nothing" in line]
        assert summary == ["Second slot watches nothing: 7 listed channels (drop_channel=1, drops_usable=1, "
                           "campaign=2, check_failed=1, not_checked=2)"]
        assert svc.side_idle == {"drop_channel": 1, "drops_usable": 1, "campaign": 2,
                                 "check_failed": 1, "not_checked": 2}
        assert points_lines(tw, "side_idle") == [{"count": 7, "reasons": (
            "1 watched for drops, 1 usable by drops, 2 with a campaign for a game TDM mines, "
            "1 drops check failed, 2 not checked yet")}]
        c2.online = False
        svc._note_side_idle(None)
        assert svc.side_idle == {"offline": 1, "drop_channel": 1, "drops_usable": 1, "campaign": 1,
                                 "check_failed": 1, "not_checked": 2}
        assert len(points_lines(tw, "side_idle")) == 2
        assert second_slot_lines(caplog)[-1].endswith("(offline=1, drop_channel=1, drops_usable=1, "
                                                       "campaign=1, check_failed=1, not_checked=2)")
        for channel in (drop, usable, flag, c1, u, f):
            channel.online = False
        c2.online, c2.banned = True, True
        svc._note_side_idle(None)
    assert svc.side_idle == {"offline": 6, "banned": 1}
    assert second_slot_lines(caplog)[-1] == "Second slot watches nothing: no listed channel is live"
    assert points_lines(tw, "side_idle_none_live") == [{}]


def test_no_listed_channel_counts_as_none_live(caplog):
    svc, tw = reason_service([])
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc._note_side_idle(None)
    assert svc.side_idle == {}
    assert second_slot_lines(caplog) == ["Second slot watches nothing: no listed channel is live"]


def test_a_reason_change_logs_the_channel_at_debug(caplog):
    # every listed channel repeats after each reload pause: debug only
    svc, tw, (drop, usable, flag, c1, c2, u, f) = seven_idle_channels()
    with caplog.at_level(logging.DEBUG, logger="TwitchDrops"):
        svc._note_side_idle(None)
        svc._note_side_idle(None)
        c1.online = False
        svc._note_side_idle(None)
    records = [r for r in caplog.records if r.getMessage().startswith("Second slot: ")]
    assert [r.getMessage() for r in records] == [
        "Second slot: DROP drop_channel", "Second slot: USABLE drops_usable", "Second slot: FLAG not_checked",
        "Second slot: C1 campaign", "Second slot: C2 campaign", "Second slot: U not_checked",
        "Second slot: F check_failed", "Second slot: C1 offline",
    ]
    assert all(r.levelno == logging.DEBUG for r in records)


@pytest.mark.asyncio
async def test_side_watch_end_logs_the_reason(caplog):
    a = chan(1, "a")
    svc, tw = reason_service([a])
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        assert svc.side_channel is a and svc.side_idle is None
        svc._side_drops[a.broadcast_id] = (("camp",), time.monotonic(), ())  # a campaign appeared
        await settle()
    assert svc.side_channel is None
    lines = second_slot_lines(caplog)
    assert lines.count("Second slot stopped watching A: campaign") == 1
    assert points_lines(tw, "side_stopped") == [{"channel": "A", "reason": "with a campaign for a game TDM mines"}]
    assert "Second slot watches nothing: 1 listed channels (campaign=1)" in lines
    assert svc.side_idle == {"campaign": 1}
    await stopped(svc)


@pytest.mark.asyncio
async def test_a_tick_that_ends_the_side_watch_logs_the_reason_once(monkeypatch, caplog):
    # the watcher sleeps long, so the tick sees the campaign first and ends the watch itself
    monkeypatch.setattr(idle_mod, "SIDE_WATCH_SECONDS", 10)
    a = chan(1, "a")
    svc, tw = reason_service([a])
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        assert svc.side_channel is a
        svc._side_drops[a.broadcast_id] = (("camp",), time.monotonic(), ())
        svc.poke()
        await settle()
    assert svc.side_channel is None and svc.side_idle == {"campaign": 1}
    assert second_slot_lines(caplog).count("Second slot stopped watching A: campaign") == 1
    assert points_lines(tw, "side_stopped") == [{"channel": "A", "reason": "with a campaign for a game TDM mines"}]
    await stopped(svc)


@pytest.mark.asyncio
async def test_a_side_watch_cancelled_by_a_stop_logs_no_reason(caplog):
    a = chan(1, "a")
    svc, tw = reason_service([a])
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        a.online = False
        await stopped(svc)
        await settle()
    assert points_lines(tw, "side_stopped") == []
    assert not any("stopped watching" in line for line in second_slot_lines(caplog))


@pytest.mark.asyncio
async def test_a_new_campaign_answer_logs_its_campaigns(caplog):
    svc, tw = side_service([])
    mine(tw, "x")
    a = chan(1, "a")
    campaigns = [{"id": "1", "name": "C1", "game": {"displayName": "G1"}}, {"id": "2", "name": "C2"}]
    a.fetch_drop_campaigns = AsyncMock(return_value=campaigns)
    with caplog.at_level(logging.DEBUG, logger="TwitchDrops"):
        await svc._read_side_drops([a])
        assert svc._side_drops[a.broadcast_id][0] == ("1", "2")
        assert svc._side_drops[a.broadcast_id][2] == ("G1: C1", "C2")
        # the same answer through track() after a cleanup: a new object of the same broadcast
        a2 = chan(1, "a")
        a2._stream = SimpleNamespace(drops_enabled=True)
        a2.game = None
        a2._check_drops_enabled = lambda result, game: False
        a2.fetch_drop_campaigns = AsyncMock(return_value=campaigns)
        await svc._check_drops([a2])
        svc._store_side_drops(a, a.broadcast_id, campaigns, 0.0)
        # a campaign without a game or a name counts only; it is for a mined game, so the stream is blocked
        svc._store_side_drops(a, a.broadcast_id, [*campaigns, {"id": "x"}], 0.0)
        svc._store_side_drops(a, a.broadcast_id, [], 0.0)  # null and [] both mean no campaign: a flapping answer shows
        svc._store_side_drops(a, a.broadcast_id, [], 0.0)
        svc._store_side_drops(a, 999, [], 0.0)  # an unread broadcast without a campaign: nothing to say
    assert second_slot_lines(caplog) == [
        "Second slot: A's stream lists 2 drops campaigns (G1: C1, C2) (ignored)",
        "Second slot: A's stream lists 3 drops campaigns (G1: C1, C2)",
        "Second slot: A's stream lists no drops campaign any more",
    ]


@pytest.mark.asyncio
async def test_the_reason_is_logged_again_after_an_idle_restart(caplog):
    c1 = chan(1, "c1", drops=False)
    c1.fetch_drop_campaigns = AsyncMock(return_value=[{"id": "camp"}])
    svc, tw = reason_service([c1])
    with caplog.at_level(logging.DEBUG, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        assert svc.side_idle == {"campaign": 1}
        svc.stop()
        assert svc.side_idle is None
        svc.enter(side=True)
        assert svc.side_idle is None
        await settle()
    assert svc.side_idle == {"campaign": 1}
    messages = [r.getMessage() for r in caplog.records]
    summary = "Second slot watches nothing: 1 listed channels (campaign=1)"
    assert messages.count(summary) == 2 and messages.count("Second slot: C1 campaign") == 2
    second_start = len(messages) - 1 - messages[::-1].index("Idle watching started in the second slot")
    assert summary in messages[second_start:]
    await stopped(svc)


@pytest.mark.asyncio
async def test_candidates_but_no_pick_say_visited_or_limit(caplog):
    a, b = chan(1, "a"), chan(2, "b")
    svc, tw = reason_service([a, b])
    tw.settings.idle_channel_options = {"a": {"streak_only": True}, "b": {"streak_only": True}}
    svc.visited = {a.broadcast_id: a.id, b.broadcast_id: b.id}
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
    assert svc.side_channel is None and svc.side_idle == {"visited_or_limit": 2}
    assert "Second slot watches nothing: 2 listed channels (visited_or_limit=2)" in second_slot_lines(caplog)
    assert points_lines(tw, "side_idle") == [{"count": 2, "reasons": "2 visited or at their points limit"}]
    await stopped(svc)


@pytest.mark.asyncio
async def test_a_watch_after_a_logged_stop_logs_again(caplog):
    a = chan(1, "a")
    svc, tw = reason_service([a])
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        svc.enter(side=True)
        await settle()
        svc._side_drops[a.broadcast_id] = (("camp",), time.monotonic(), ())
        await settle()
        assert svc.side_channel is None and points_lines(tw, "side_again") == []
        svc._side_drops[a.broadcast_id] = ((), time.monotonic(), ())
        svc.poke()
        await settle()
        assert svc.side_channel is a and svc.side_idle is None
        svc.poke()
        await settle()
    assert second_slot_lines(caplog).count("Second slot watches A again") == 1
    assert points_lines(tw, "side_again") == [{"channel": "A"}]
    await stopped(svc)


@pytest.mark.asyncio
async def test_quiet_restart_after_a_reload_logs_nothing(caplog):
    a, drop = chan(1, "a"), chan(9, "d", drops=True)
    svc, tw = reason_service([a], drop=drop)
    svc.refresh_points = AsyncMock()
    svc.enter(side=True)
    await settle()
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        tw._state = State.CHANNELS_CLEANUP
        svc.stop()
        await settle()
        tw._state = State.CHANNEL_SWITCH
        svc.enter(side=True)
        await settle()
    assert svc.side_channel is a and svc.side_idle is None
    assert second_slot_lines(caplog) == []
    assert caplog.text.count("Idle watching A in the second slot") == 0
    await stopped(svc)
