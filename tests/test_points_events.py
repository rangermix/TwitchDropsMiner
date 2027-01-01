"""Channel points events of idle watching: topics, raids, moments, predictions and chat presence."""

import asyncio
import contextlib
import json
import logging
import math
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

import src.services.chat_presence as chat_mod
import src.services.idle_watch as idle_mod
import src.services.points_common as points_common
import src.services.predictions as pred_mod
from src.api.gql_client import GQLClient
from src.config import MAX_WEBSOCKETS, WS_TOPICS_LIMIT, ClientType, State, WebsocketTopic
from src.core.client import Twitch
from src.exceptions import (
    ExitRequest,
    GQLException,
    GQLServerError,
    MinerException,
    RequestException,
)
from src.services.chat_presence import ChatPresence
from src.services.idle_watch import IdleWatchService
from src.services.points_history import PointsHistory
from src.services.predictions import PredictionStrategy
from src.web.managers.settings import SettingsManager
from src.websocket.pool import WebsocketPool
from tests.test_idle_points import POINTS_OPTIONS
from tests.test_idle_watch import fake, loop_service
from tests.test_session_lifecycle import miner


ON = {"predictions_enabled": True, "follow_raids": True, "claim_moments": True, "join_chat": True}


def chan(cid, login, *, online=True):
    return SimpleNamespace(id=cid, login=login, name=login.upper(), online=online, banned=False, broadcast_id=cid * 10)


def setup(*, reply=None, **options):
    """A running idle service watching a; a and b are listed and live, z is tracked but not listed."""
    a, b, z = chan(1, "a"), chan(2, "b"), chan(9, "z")
    tw = SimpleNamespace(
        channels={1: a, 2: b, 9: z},
        settings=SimpleNamespace(**(POINTS_OPTIONS | ON | options), idle_channels=["a", "b"], proxy=""),
        gql_request=AsyncMock(return_value=reply),
        gui=SimpleNamespace(points=MagicMock(), websockets=MagicMock()),
        can_watch=MagicMock(return_value=False),
        is_mining_time=MagicMock(return_value=True),
        logged_in_user_id=lambda: 42,
    )
    tw.watching_channel = SimpleNamespace(get_with_default=lambda d: tw._watching)
    tw._watching = a
    tw.websocket = WebsocketPool(tw)
    svc = IdleWatchService(tw)
    svc._task = MagicMock(done=lambda: False)
    svc.watched = a
    svc.balances = {1: 1000, 2: 1000}
    return svc, tw, a, b


def subscribed(tw):
    return {name for ws in tw.websocket.websockets for name in ws.topics}


def sent(tw):
    return [c.args[0] for c in tw.gql_request.call_args_list]


def logged(tw):
    return [c.args[0] for c in tw.gui.points.log.call_args_list]


def fail_after_sending(tw, error):
    """Make the request fail once it left the queue: the client asked dispatch_allowed and sent it."""
    async def gql(op):
        assert op.dispatch_allowed() is True
        raise error

    tw.gql_request.side_effect = gql


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


# --- topics ---


ALL = {
    "predictions-user-v1.42", "predictions-channel-v1.1", "predictions-channel-v1.2",
    "community-moments-channel-v1.1", "community-moments-channel-v1.2", "raid.1",
}


def test_sync_subscribes_the_enabled_features_for_live_listed_channels():
    svc, tw, *_ = setup()
    svc.events.sync()
    # z is tracked but not listed; the raid topic is only for the watched channel
    assert subscribed(tw) == ALL


@pytest.mark.parametrize(("option", "gone"), [
    ("predictions_enabled", {"predictions-user-v1.42", "predictions-channel-v1.1", "predictions-channel-v1.2"}),
    ("claim_moments", {"community-moments-channel-v1.1", "community-moments-channel-v1.2"}),
    ("follow_raids", {"raid.1"}),
])
def test_turning_a_feature_off_removes_its_topics(option, gone):
    svc, tw, *_ = setup()
    svc.events.sync()
    setattr(tw.settings, option, False)
    svc.events.sync()
    assert subscribed(tw) == ALL - gone
    setattr(tw.settings, option, True)
    svc.events.sync()
    assert subscribed(tw) == ALL


@pytest.mark.parametrize(("key", "option", "on_a", "every"), [
    ("predictions", "predictions_enabled", {"predictions-user-v1.42", "predictions-channel-v1.1"},
     {"predictions-user-v1.42", "predictions-channel-v1.1", "predictions-channel-v1.2"}),
    ("moments", "claim_moments", {"community-moments-channel-v1.1"},
     {"community-moments-channel-v1.1", "community-moments-channel-v1.2"}),
    ("raids", "follow_raids", {"raid.1"}, {"raid.1"}),
])
@pytest.mark.asyncio
async def test_topics_follow_the_channel_override(key, option, on_a, every):
    off = {"predictions_enabled": False, "claim_moments": False, "follow_raids": False}
    svc, tw, *_ = setup(**off)
    # global off, a turned on: only a's topics of that feature
    tw.settings.idle_channel_options = {"a": {key: True}}
    svc.events.sync()
    assert subscribed(tw) == on_a
    # global on, both channels turned off: none of that feature's topics
    setattr(tw.settings, option, True)
    tw.settings.idle_channel_options = {"a": {key: False}, "b": {key: False}}
    svc.events.sync()
    assert subscribed(tw) == set()
    tw.settings.idle_channel_options = {}
    svc.events.sync()
    assert subscribed(tw) == every


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["offline", "override off"])
async def test_the_user_topic_stays_while_a_bet_waits_for_its_result(change):
    svc, tw, a, b = setup()
    svc.events.sync()
    svc.events.predictions._placed["e1"] = None
    if change == "offline":
        a.online = b.online = False
    else:
        tw.settings.idle_channel_options = {"a": {"predictions": False}, "b": {"predictions": False}}
    svc.events.sync()
    assert "predictions-user-v1.42" in subscribed(tw)
    assert not {"predictions-channel-v1.1", "predictions-channel-v1.2"} & subscribed(tw)
    svc.events.predictions._placed.clear()
    svc.events.sync()
    assert "predictions-user-v1.42" not in subscribed(tw)


@pytest.mark.asyncio
async def test_the_raid_override_follows_the_side_channel():
    svc, tw, a, b = setup(follow_raids=False)
    tw.settings.idle_channel_options = {"b": {"raids": True}}
    svc.events.sync()
    assert "raid.1" not in subscribed(tw) and "raid.2" not in subscribed(tw)  # b is not watched
    svc.watched = b  # the side channel in side mode
    svc.events.sync()
    assert "raid.2" in subscribed(tw) and "raid.1" not in subscribed(tw)


def test_raid_topic_follows_the_watched_channel_and_offline_channels_lose_theirs():
    svc, tw, a, b = setup()
    svc.events.sync()
    svc.watched = b
    a.online = False
    svc.events.sync()
    assert subscribed(tw) == {
        "predictions-user-v1.42", "predictions-channel-v1.2", "community-moments-channel-v1.2", "raid.2",
    }


def test_stop_and_pause_remove_every_topic_and_other_topics_stay():
    svc, tw, *_ = setup()
    other = WebsocketTopic("User", "Drops", 42, AsyncMock())
    tw.websocket.add_topics([other])
    svc.events.sync()
    svc.stop()
    assert subscribed(tw) == {"user-drop-events.42"}
    svc._task = MagicMock(done=lambda: False)
    svc.points_paused = True
    svc.events.sync()
    assert subscribed(tw) == {"user-drop-events.42"}
    svc.points_paused = False
    svc._task = MagicMock(done=lambda: True)  # the loop ended
    svc.events.sync()
    assert subscribed(tw) == {"user-drop-events.42"}


def fill(tw, count):
    tw.websocket.add_topics([WebsocketTopic("Channel", "StreamState", i, AsyncMock()) for i in range(1000, 1000 + count)])


def test_topic_limit_keeps_room_for_untracked_listed_channels_and_is_logged_once(caplog):
    svc, tw, *_ = setup()
    capacity = MAX_WEBSOCKETS * WS_TOPICS_LIMIT
    tw.settings.idle_channels.append("c")  # listed, not tracked yet: its 2 stream topics stay free
    fill(tw, capacity - 5)
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        svc.events.sync()
        svc.events.sync()
    assert len(subscribed(tw)) == capacity - 2  # 3 of the 6 topics fit
    assert logged(tw).count("topic_limit") == 1
    assert len([r for r in caplog.records if "Topic limit" in r.message]) == 1
    # room again: the rest is added and a later limit is logged again
    tw.websocket.remove_topics([f"video-playback-by-id.{i}" for i in range(1000, 1010)])
    svc.events.sync()
    assert subscribed(tw) >= ALL
    tw.settings.follow_raids = False
    svc.events.sync()
    # fill the pool up to the 2 reserved slots
    tw.websocket.add_topics([WebsocketTopic("Channel", "StreamState", i, AsyncMock()) for i in range(2000, 2008)])
    tw.settings.follow_raids = True
    svc.events.sync()
    assert logged(tw).count("topic_limit") == 2


def test_a_pool_limit_error_is_caught_and_logged_once():
    svc, tw, *_ = setup()
    tw.websocket.add_topics = MagicMock(side_effect=MinerException("Maximum topics limit has been reached"))
    svc.events.sync()
    svc.events.sync()
    assert logged(tw).count("topic_limit") == 1


@pytest.mark.asyncio
async def test_the_loop_drops_its_topics_when_it_ends_by_itself_but_not_a_newer_runs(monkeypatch):
    svc, tw = loop_service([fake(1, 10)])
    svc.events = MagicMock()
    svc._chat = MagicMock()
    tw.is_mining_time.side_effect = None
    tw.is_mining_time.return_value = False  # not allowed: the loop ends by itself
    svc.enter()
    await asyncio.wait_for(svc._task, 1)
    svc.events.clear.assert_called_once()
    svc._chat.leave.assert_called_once()
    # a stopped run that finishes after a new run started leaves the new run's events alone
    tw.is_mining_time.return_value = True
    svc.enter()
    old = svc._task
    await asyncio.sleep(0)
    svc.stop()
    svc.events.clear.reset_mock()
    svc.enter()
    await asyncio.gather(old, return_exceptions=True)
    svc.events.clear.assert_not_called()
    svc.stop()


@pytest.mark.asyncio
async def test_tick_syncs_topics_and_follows_the_chat_of_the_watched_channel():
    svc, tw = loop_service([fake(1, 10)])
    svc._task = MagicMock(done=lambda: False)
    svc._reader = SimpleNamespace(read_new=AsyncMock(return_value=False), read_due=AsyncMock(), note_read=MagicMock())
    svc.events = MagicMock()
    svc._chat = MagicMock()
    tw.settings.join_chat = True
    await svc._tick()
    svc.events.sync.assert_called_once()
    svc._chat.follow.assert_called_with(svc.watched)
    tw.settings.join_chat = False
    await svc._tick()
    svc._chat.follow.assert_called_with(None)
    tw.settings.join_chat = True
    tw.can_watch.return_value = True  # drops can use it: handed over, no chat
    svc._chat.follow.reset_mock()
    await svc._tick()
    svc._chat.follow.assert_not_called()


# --- raids ---


def raid(raid_id="r1", target="t"):
    return {"type": "raid_update_v2", "raid": {"id": raid_id, "target_login": target}}


@pytest.mark.asyncio
async def test_a_raid_on_the_watched_channel_is_joined_once_with_single_attempt():
    svc, tw, *_ = setup(reply={"data": {"joinRaid": {"raid": {"id": "r1"}}}})
    await svc.events.process_raid(1, raid())
    await svc.events.process_raid(1, raid())  # the countdown repeats the message
    [op] = sent(tw)
    assert op["operationName"] == "JoinRaid" and op["variables"] == {"input": {"raidID": "r1"}}
    assert op.single_attempt is True
    tw.gui.points.log.assert_called_once_with("raid_joined", channel="A", target="t")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["other listed channel", "unlisted", "can_watch", "paused", "off", "stopped", "hours"])
async def test_raid_refusals(case):
    svc, tw, *_ = setup()
    channel_id = {"other listed channel": 2, "unlisted": 9}.get(case, 1)
    if case == "unlisted":
        tw._watching = svc.watched = tw.channels[9]
    tw.can_watch.return_value = case == "can_watch"
    svc.points_paused = case == "paused"
    tw.settings.follow_raids = case != "off"
    if case == "stopped":
        svc._task = MagicMock(done=lambda: True)
    tw.is_mining_time.return_value = case != "hours"
    await svc.events.process_raid(channel_id, raid())
    assert sent(tw) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    None, [], "raid", {}, {"type": "raid_update_v2"}, {"type": "raid_update_v2", "raid": "r"},
    {"type": "raid_update_v2", "raid": {"id": 5}}, {"type": "raid_update_v2", "raid": {"id": ""}},
    {"type": "raid_go_v2", "raid": {"id": "r1"}},
])
async def test_malformed_raid_messages_are_ignored(message):
    svc, tw, *_ = setup()
    await svc.events.process_raid(1, message)
    assert sent(tw) == []


def browser_gql(tw, reply):
    """The real GQL client answering with reply through the browser path."""
    browser = SimpleNamespace(gql=AsyncMock(return_value=reply))
    auth = SimpleNamespace(validate=AsyncMock(return_value=SimpleNamespace(
        browser_active=True, _twitch=SimpleNamespace(_browser=browser),
    )))
    tw.gql_request = GQLClient(MagicMock(), auth, ClientType.WEB).request
    return browser


@pytest.mark.asyncio
async def test_integrity_check_failed_on_join_raid_is_logged_and_never_resent():
    svc, tw, *_ = setup()
    browser = browser_gql(tw, {"errors": [{"message": "IntegrityCheckFailed", "path": ["joinRaid"]}],
                               "data": {"joinRaid": None}})
    await svc.events.process_raid(1, raid())
    await svc.events.process_raid(1, raid())
    browser.gql.assert_awaited_once()
    assert browser.gql.call_args.kwargs == {"single_attempt": True}
    tw.gui.points.log.assert_called_once_with("raid_failed", channel="A", code="GQLException")


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply", "code"), [
    ({"data": {"joinRaid": {"error": {"code": "RAID_EXPIRED"}}}}, "RAID_EXPIRED"),
    ({"data": {"joinRaid": None}}, "unknown"),
    ({"data": {}}, "unknown"),
    ({"data": {"joinRaid": {"error": {"code": 3}}}}, "unknown"),
])
async def test_join_raid_error_replies(reply, code):
    svc, tw, *_ = setup(reply=reply)
    await svc.events.process_raid(1, raid())
    tw.gui.points.log.assert_called_once_with("raid_failed", channel="A", code=code)


@pytest.mark.asyncio
async def test_join_raid_timeout_is_a_failure(monkeypatch):
    import src.services.points_events as events_mod

    monkeypatch.setattr(events_mod, "MUTATION_TIMEOUT", 0.01)
    svc, tw, *_ = setup()

    async def slow(op):
        assert op.dispatch_allowed() is True
        await asyncio.sleep(1)

    tw.gql_request = slow
    await svc.events.process_raid(1, raid())
    tw.gui.points.log.assert_called_once_with("raid_failed", channel="A", code="TimeoutError")


# --- moments ---


def moment(moment_id="m1"):
    return {"type": "active", "data": {"moment_id": moment_id, "channel_id": "2"}}


MOMENT_OK = {"data": {"claimCommunityMoment": {"moment": {"id": "m1"}, "error": None}}}


@pytest.mark.asyncio
async def test_a_moment_on_any_live_listed_channel_is_claimed_once():
    svc, tw, *_ = setup(reply=MOMENT_OK)
    await svc.events.process_moment(2, moment())
    await svc.events.process_moment(2, moment())
    [op] = sent(tw)
    assert op["operationName"] == "CommunityMomentCallout_Claim"
    assert op["variables"] == {"input": {"momentID": "m1"}}
    assert op.single_attempt is True  # a claim that may have run is not resent
    tw.gui.points.log.assert_called_once_with("moment_claimed", channel="B")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unlisted", "can_watch", "paused", "off", "offline", "stopped"])
async def test_moment_refusals(case):
    svc, tw, a, b = setup(reply=MOMENT_OK)
    channel_id = 9 if case == "unlisted" else 2
    tw.can_watch.return_value = case == "can_watch"
    svc.points_paused = case == "paused"
    tw.settings.claim_moments = case != "off"
    b.online = case != "offline"
    if case == "stopped":
        svc._task = MagicMock(done=lambda: True)
    await svc.events.process_moment(channel_id, moment())
    assert sent(tw) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    None, {"type": "active"}, {"type": "active", "data": {"moment_id": 1}}, {"type": "inactive", "data": {"moment_id": "m"}},
])
async def test_malformed_moment_messages_are_ignored(message):
    svc, tw, *_ = setup(reply=MOMENT_OK)
    await svc.events.process_moment(2, message)
    assert sent(tw) == []


@pytest.mark.asyncio
async def test_a_refused_moment_claim_is_not_logged_as_claimed(caplog):
    svc, tw, *_ = setup(reply={"data": {"claimCommunityMoment": {"moment": None, "error": {"code": "NOT_FOUND"}}}})
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        await svc.events.process_moment(2, moment())
    assert logged(tw) == []
    assert "NOT_FOUND" in caplog.text


# --- prediction strategy and stake ---


def outcomes(*pairs):
    return [{"id": f"o{i}", "title": f"T{i}", "total_users": u, "total_points": p} for i, (u, p) in enumerate(pairs)]


@pytest.mark.parametrize(("strategy", "pairs", "expected"), [
    # two outcomes
    ("most_voted", [(10, 100), (20, 50)], 1),
    ("most_voted", [(10, 100), (10, 500)], 0),  # tie keeps the first
    ("favourite", [(10, 100), (20, 50)], 0),
    ("favourite", [(10, 100), (20, 100)], 0),
    ("high_odds", [(10, 100), (20, 50)], 1),
    ("high_odds", [(10, 0), (20, 50)], 0),  # zero points: the largest payout
    ("high_odds", [(0, 0), (0, 0)], 0),
    ("smart", [(55, 100), (45, 50)], 1),  # split 55/45 within 20: high_odds
    ("smart", [(60, 100), (40, 50)], 1),  # gap exactly 20: still within
    ("smart", [(61, 100), (39, 50)], 0),  # gap 22: most_voted
    ("smart", [(0, 100), (0, 50)], 1),  # no users: an even split
    # three and more outcomes; smart reads the split of the two outcomes with the most users
    ("most_voted", [(1, 1), (5, 1), (5, 1)], 1),
    ("favourite", [(1, 0), (1, 0), (1, 0)], 0),
    ("high_odds", [(1, 30), (1, 10), (1, 10), (1, 20)], 1),
    ("smart", [(50, 10), (50, 20), (900, 30)], 2),  # 900 vs 50 (the first two are even): most_voted
    # a close pair bets the one of the two with fewer points, never a third outcome
    ("smart", [(90, 30), (10, 20), (95, 50)], 0),  # 95 vs 90: 30 < 50; the 20-point outcome is not in the pair
    ("smart", [(90, 30), (10, 20), (90, 0)], 2),  # 90 vs 90
    ("smart", [(10, 1), (61, 30), (39, 20)], 1),  # 61 vs 39, gap 22: most_voted
    ("smart", [(10, 1), (60, 30), (40, 20)], 2),  # 60 vs 40, gap 20: fewer points of the pair
    ("smart", [(1, 0), (45, 10), (55, 10)], 1),  # a points tie within the pair keeps the earlier outcome
    ("smart", [(50, 10), (1, 0), (50, 10)], 0),
    ("smart", [(5, 0), (0, 0), (5, 9), (0, 0)], 0),
    ("smart", [(0, 0), (0, 9), (0, 5), (0, 0)], 0),  # no users: the pair is the first two
    ("smart", [(0, 9), (0, 5), (0, 0)], 1),
    ("smart", [(100, 1), (40, 2), (60, 3), (60, 4)], 0),  # 100 vs 60 (a tie keeps the earlier 60): most_voted
])
def test_strategies(strategy, pairs, expected):
    assert PredictionStrategy.choose(strategy, outcomes(*pairs)) == expected


def test_strategy_needs_two_outcomes_and_ignores_bad_counts():
    assert PredictionStrategy.choose("smart", outcomes((1, 1))) is None
    assert PredictionStrategy.choose("most_voted", []) is None
    bad = [{"id": "a", "total_users": "9", "total_points": -5}, {"id": "b", "total_users": True, "total_points": 1}]
    assert PredictionStrategy.choose("most_voted", bad) == 0
    assert PredictionStrategy.choose("high_odds", bad) == 0


@pytest.mark.parametrize(("balance", "percent", "maximum", "expected"), [
    (0, 5, 1000, 0),
    (199, 5, 1000, 9),  # rounded down: below the 10-point minimum
    (200, 5, 1000, 10),
    (10**9, 5, 1000, 1000),
    (10**9, 100, 250000, 250000),
    (15, 100, 1000, 15),
    (-50, 5, 1000, 0),
])
def test_amount(balance, percent, maximum, expected):
    assert PredictionStrategy.amount(balance, percent, maximum) == expected


def delay_of(event, timing="before_close", seconds=6, percent=50):
    return pred_mod.Predictions._delay(event, timing, seconds, percent)


def started(created, window):
    start = (datetime.now(UTC) + timedelta(seconds=created)).isoformat()
    return {"created_at": start, "prediction_window_seconds": window}


@pytest.mark.parametrize(("created", "window", "timing", "seconds", "percent", "expected"), [
    (-60, 120, "before_close", 6, 50, 54),
    (0, 3, "before_close", 6, 50, 0),  # less than the delay left: bet right away
    (-600, 120, "before_close", 6, 50, 0),
    (0, 120, "before_close", 0, 50, 119),  # never later than 1 second before the lock
    (0, 120, "before_close", 5000, 50, 0),
    (-10, 120, "after_open", 30, 50, 20),
    (-50, 120, "after_open", 30, 50, 0),  # already past
    (0, 120, "after_open", 3600, 50, 119),  # too long: just before the lock
    (-10, 120, "after_open", 0, 50, 0),
    (0, 120, "percent", 6, 25, 30),
    (-40, 120, "percent", 6, 25, 0),
    (0, 120, "percent", 6, 99, 118.8),
    (0, 1, "percent", 6, 50, 0),  # a 1 second window: the clamp is the start
])
def test_delay(created, window, timing, seconds, percent, expected):
    assert delay_of(started(created, window), timing, seconds, percent) == pytest.approx(expected, abs=1)


@pytest.mark.parametrize("event", [
    {"created_at": "2026-11-26T12:00:00.123456789Z", "prediction_window_seconds": 0},
    {"created_at": "2026-11-26T12:00:00", "prediction_window_seconds": 60},  # no time zone
    {"created_at": "yesterday", "prediction_window_seconds": 60},
    {"created_at": None, "prediction_window_seconds": 60},
    {"created_at": "2026-11-26T12:00:00Z", "prediction_window_seconds": "60"},
    {"created_at": "2026-11-26T12:00:00Z", "prediction_window_seconds": True},
])
@pytest.mark.parametrize("timing", ["before_close", "after_open", "percent"])
def test_delay_of_a_malformed_event_is_none(event, timing):
    assert delay_of(event, timing) is None


def test_delay_reads_nanosecond_timestamps():
    start = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
    assert delay_of({"created_at": start, "prediction_window_seconds": 60}) == pytest.approx(54, abs=2)


# --- predictions ---


def event(event_id="e1", status="ACTIVE", window=60, ago=60, pairs=((10, 100), (20, 50))):
    start = (datetime.now(UTC) - timedelta(seconds=ago)).isoformat()
    return {"type": "event-updated", "data": {"event": {
        "id": event_id, "status": status, "title": "Who wins?", "created_at": start,
        "prediction_window_seconds": window, "outcomes": outcomes(*pairs),
    }}}


BET_OK = {"data": {"makePrediction": {"prediction": {"id": "p"}, "error": None}}}


@pytest.mark.asyncio
async def test_a_bet_is_placed_once_with_the_stake_and_single_attempt():
    svc, tw, *_ = setup(reply=BET_OK, prediction_strategy="most_voted")
    await svc.events.predictions.process_event(1, event())
    await settle()
    await svc.events.predictions.process_event(1, event())  # a later update of the same event
    await settle()
    [op] = sent(tw)
    variables = op["variables"]["input"]
    assert op["operationName"] == "MakePrediction" and op.single_attempt is True
    assert (variables["eventID"], variables["outcomeID"], variables["points"]) == ("e1", "o1", 50)
    assert re.fullmatch(r"[0-9a-f]{32}", variables["transactionID"])
    tw.gui.points.log.assert_called_once_with("bet_placed", points=50, outcome="T1", channel="A", title="Who wins?")


@pytest.mark.asyncio
async def test_the_bet_uses_the_latest_outcomes_and_the_max_points():
    svc, tw, *_ = setup(reply=BET_OK, prediction_delay_seconds=1, prediction_strategy="most_voted", prediction_max_points=300)
    svc.balances[2] = 10**7
    await svc.events.predictions.process_event(2, event(window=2, ago=0.95, pairs=((10, 1), (20, 1))))
    await svc.events.predictions.process_event(2, event(window=2, ago=0.95, pairs=((30, 1), (20, 1))))
    await asyncio.sleep(0.2)
    [op] = sent(tw)
    assert op["variables"]["input"]["outcomeID"] == "o0"
    assert op["variables"]["input"]["points"] == 300


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["LOCKED", "CANCELED", "RESOLVED"])
async def test_an_event_that_ends_before_the_timer_gets_no_bet(status):
    svc, tw, *_ = setup(reply=BET_OK, prediction_delay_seconds=1)
    await svc.events.predictions.process_event(1, event(window=2, ago=0.95))
    await svc.events.predictions.process_event(1, event(status=status, window=2, ago=0.95))
    await asyncio.sleep(0.2)
    assert sent(tw) == []
    assert svc.events.predictions._timers == {}


@pytest.mark.asyncio
async def test_an_event_that_ends_while_its_channel_is_not_tracked_gets_no_bet():
    # between CHANNELS_CLEANUP and track() the listed channel is missing; a kept timer must still end
    svc, tw, *_ = setup(reply=BET_OK, prediction_delay_seconds=1)
    preds = svc.events.predictions
    await preds.process_event(1, event(window=2, ago=0.95))
    a = tw.channels.pop(1)
    await preds.process_event(1, event(status="LOCKED", window=2, ago=0.95))
    tw.channels[1] = a
    await asyncio.sleep(0.2)
    assert sent(tw) == [] and preds._timers == {} and "e1" in preds._handled


@pytest.mark.asyncio
async def test_a_bet_due_while_the_loop_is_down_waits_for_the_next_update(caplog):
    # a reload keeps the armed timer; firing then must not use the event up
    svc, tw, *_ = setup(reply=BET_OK, prediction_delay_seconds=1, prediction_strategy="most_voted")
    preds = svc.events.predictions
    running = svc._task
    await preds.process_event(1, event(window=2, ago=0.95))
    svc._task = None  # the loop is down for the reload
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        await asyncio.sleep(0.2)
    assert "Bet on prediction e1 waits" in caplog.text
    assert sent(tw) == [] and "e1" not in preds._handled and preds._timers == {}
    svc._task = running
    await preds.process_event(1, event(window=2, ago=1.0))
    await asyncio.sleep(0.2)
    assert len(sent(tw)) == 1


@pytest.mark.asyncio
async def test_a_status_change_seen_only_at_send_time_refuses_the_bet():
    svc, tw, *_ = setup(reply=BET_OK)
    preds = svc.events.predictions
    message = event(window=2, ago=0.95)
    await preds.process_event(1, message)
    message["data"]["event"]["status"] = "LOCKED"  # the stored object changed without a message
    await preds.bet("e1")
    assert sent(tw) == []
    assert logged(tw) == ["bet_skipped"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "balance 0", "balance 199", "balance unknown", "paused", "off", "can_watch", "offline", "stopped", "hours",
    "one outcome", "no outcome id",
])
async def test_bet_refusals_at_send_time(case):
    svc, tw, a, _ = setup(reply=BET_OK)
    preds = svc.events.predictions
    pairs = ((10, 1),) if case == "one outcome" else ((10, 1), (20, 1))
    message = event(window=600, ago=0, pairs=pairs)
    if case == "no outcome id":
        for o in message["data"]["event"]["outcomes"]:
            o["id"] = ""
    await preds.process_event(1, message)
    preds.clear()  # cancel the timer: the bet is sent by hand below, after the change
    await preds.process_event(1, message)
    preds._timers.pop("e1").cancel()
    if case.startswith("balance"):
        if case == "balance unknown":
            del svc.balances[1]
        else:
            svc.balances[1] = int(case.split()[1])
    svc.points_paused = case == "paused"
    tw.settings.predictions_enabled = case != "off"
    tw.can_watch.return_value = case == "can_watch"
    a.online = case != "offline"
    tw.is_mining_time.return_value = case != "hours"
    if case == "stopped":
        svc._task = MagicMock(done=lambda: True)
    await preds.bet("e1")
    await preds.bet("e1")  # handled: no second try either
    assert sent(tw) == []
    # a bet that may not be placed now (paused, option off, ...) is not a skipped bet in the points log
    not_allowed = case in ("paused", "off", "can_watch", "offline", "stopped", "hours")
    assert logged(tw) == ([] if not_allowed else ["bet_skipped"])
    assert "e1" not in preds._latest  # the fired timer's event is not kept


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", [9, 77])
async def test_events_of_unlisted_or_unknown_channels_are_ignored(channel_id):
    svc, tw, *_ = setup(reply=BET_OK)
    await svc.events.predictions.process_event(channel_id, event())
    await settle()
    assert sent(tw) == [] and svc.events.predictions._latest == {}


@pytest.mark.asyncio
async def test_no_event_is_stored_while_the_loop_is_stopped():
    svc, tw, *_ = setup(reply=BET_OK)
    svc._task = MagicMock(done=lambda: True)
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert sent(tw) == [] and svc.events.predictions._timers == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    None, "x", {"type": "event-updated"}, {"type": "event-updated", "data": {"event": "e"}},
    {"type": "event-updated", "data": {"event": {"id": 5, "status": "ACTIVE"}}},
    {"type": "event-updated", "data": {"event": {"id": "e1", "status": "ACTIVE", "outcomes": "x"}}},
    {"type": "other", "data": event()["data"]},
])
async def test_malformed_prediction_messages_are_ignored(message):
    svc, tw, *_ = setup(reply=BET_OK)
    await svc.events.predictions.process_event(1, message)
    await settle()
    assert sent(tw) == []


@pytest.mark.asyncio
async def test_malformed_outcomes_are_skipped_at_send_time():
    svc, tw, *_ = setup(reply=BET_OK)
    message = event()
    message["data"]["event"]["outcomes"] = [{"id": "a"}, "b"]
    await svc.events.predictions.process_event(1, message)
    await settle()
    assert sent(tw) == [] and logged(tw) == ["bet_skipped"]


@pytest.mark.asyncio
async def test_a_named_bet_error_is_a_refusal_and_never_resent():
    svc, tw, *_ = setup(reply={"data": {"makePrediction": {"prediction": None, "error": {"code": "NOT_ENOUGH_POINTS"}}}})
    await svc.events.predictions.process_event(1, event())
    await settle()
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert len(sent(tw)) == 1
    tw.gui.points.log.assert_called_once_with("bet_failed", channel="A", code="NOT_ENOUGH_POINTS")
    assert "e1" in svc.events.predictions._placed
    assert svc.bets == 0  # the points were not spent


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    {"data": {"makePrediction": None}},
    {"data": {"makePrediction": {"prediction": None, "error": {}}}},  # an empty error
    {"data": {"makePrediction": {"prediction": {"id": "p"}, "error": {"code": ""}}}},
    {"data": {"makePrediction": {"prediction": None, "error": {"code": "UNKNOWN"}}}},
    {},
])
async def test_a_bet_reply_without_a_named_error_may_be_placed_and_counts_as_spent(reply):
    svc, tw, *_ = setup(reply=reply)
    await svc.events.predictions.process_event(1, event())
    await settle()
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert len(sent(tw)) == 1
    tw.gui.points.log.assert_called_once_with("bet_unknown", points=50, channel="A", title="Who wins?")
    assert "e1" in svc.events.predictions._placed
    assert svc.bets == 1
    assert [r["status"] for r in svc.bet_log.entries(42)] == ["sending"]  # still waits for its result


@pytest.mark.asyncio
async def test_a_failed_bet_request_is_not_resent():
    svc, tw, *_ = setup()
    fail_after_sending(tw, GQLException("Mutation response was not confirmed"))
    await svc.events.predictions.process_event(1, event())
    await settle()
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert tw.gql_request.await_count == 1
    tw.gui.points.log.assert_called_once_with("bet_failed", channel="A", code="GQLException")
    tw.gui.points.log.reset_mock()
    # kept like a sent bet: a result that comes anyway is logged
    await svc.events.predictions.process_result(42, result("WIN", won=120))
    tw.gui.points.log.assert_called_once_with("bet_won", points=120, channel="A", title="Who wins?")


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    TimeoutError(), aiohttp.ClientConnectionError(), aiohttp.ServerDisconnectedError(),
    RequestException("Unconfirmed HTTP response"),
    GQLServerError("Mutation response was not confirmed"),  # "service timeout" and the like
])
async def test_a_bet_without_an_answer_may_be_placed_and_its_result_is_logged(error):
    svc, tw, *_ = setup()
    fail_after_sending(tw, error)
    await svc.events.predictions.process_event(1, event())
    await settle()
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert tw.gql_request.await_count == 1
    tw.gui.points.log.assert_called_once_with("bet_unknown", points=50, channel="A", title="Who wins?")
    tw.gui.points.log.reset_mock()
    await svc.events.predictions.process_result(42, result("LOSE"))
    tw.gui.points.log.assert_called_once_with("bet_lost", channel="A", title="Who wins?")


def made(event_id="e1"):
    return {"type": "prediction-made", "data": {"prediction": {
        "event_id": event_id, "outcome_id": "o0", "points": 10, "result": None,
    }}}


@pytest.mark.asyncio
async def test_a_bet_the_account_made_elsewhere_stops_the_bet():
    svc, tw, *_ = setup(reply=BET_OK, prediction_delay_seconds=1)
    preds = svc.events.predictions
    await preds.process_result(42, made("e2"))  # before the event is seen
    await preds.process_event(1, event("e2", window=2, ago=0.95))
    await preds.process_event(1, event("e1", window=2, ago=0.95))
    await preds.process_result(42, made("e1"))  # while its timer runs
    await preds.process_result(42, made("e3"))
    await preds.process_result(42, made(""))  # no id: ignored
    await asyncio.sleep(0.2)
    await preds.process_event(1, event("e1", window=2, ago=0.95))
    await preds.bet("e1")
    assert sent(tw) == [] and logged(tw) == []
    assert preds._timers == {} and set(preds._handled) == {"e1", "e2", "e3"}
    await preds.process_event(1, event("e4", window=2, ago=0.95))  # another event still gets its bet
    await asyncio.sleep(0.2)
    assert len(sent(tw)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["LOCKED", "CANCELED", "RESOLVED"])
async def test_a_late_active_after_the_end_gets_no_bet(status):
    svc, tw, *_ = setup(reply=BET_OK, prediction_delay_seconds=1)
    preds = svc.events.predictions
    await preds.process_event(1, event(status=status, window=2, ago=0.95))  # never seen ACTIVE before
    await preds.process_event(1, event(window=2, ago=0.95))
    await asyncio.sleep(0.2)
    await preds.bet("e1")
    assert sent(tw) == [] and preds._timers == {} and "e1" in preds._handled


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"created_at": "yesterday"}, {"created_at": None}, {"created_at": "2026-11-26T12:00:00"},
    {"prediction_window_seconds": 0}, {"prediction_window_seconds": "60"},
])
async def test_an_event_without_a_usable_window_is_logged_as_skipped_once(change):
    svc, tw, *_ = setup(reply=BET_OK)
    message = event()
    message["data"]["event"].update(change)
    await svc.events.predictions.process_event(1, message)
    await svc.events.predictions.process_event(1, message)
    await settle()
    assert sent(tw) == []
    tw.gui.points.log.assert_called_once_with("bet_skipped", channel="A", title="Who wins?")
    assert "e1" not in svc.events.predictions._handled


@pytest.mark.asyncio
async def test_a_later_update_with_a_usable_window_still_gets_the_bet():
    svc, tw, *_ = setup(reply=BET_OK, prediction_delay_seconds=1)
    bad = event(window=2, ago=0.95)
    bad["data"]["event"]["created_at"] = None
    await svc.events.predictions.process_event(1, bad)
    await svc.events.predictions.process_event(1, event(window=2, ago=0.95))
    await asyncio.sleep(0.2)
    assert len(sent(tw)) == 1
    assert logged(tw) == ["bet_skipped", "bet_placed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["points paused", "can_watch", "offline", "predictions off", "outside mining hours"])
async def test_an_unusable_window_is_not_logged_when_predictions_may_not_act(case):
    svc, tw, a, _ = setup(reply=BET_OK)
    svc.points_paused = case == "points paused"
    tw.can_watch.return_value = case == "can_watch"
    a.online = case != "offline"
    tw.settings.predictions_enabled = case != "predictions off"
    tw.is_mining_time.return_value = case != "outside mining hours"
    message = event()
    message["data"]["event"]["prediction_window_seconds"] = 0
    preds = svc.events.predictions
    await preds.process_event(1, message)
    await settle()
    assert sent(tw) == [] and logged(tw) == [] and "e1" not in preds._handled


def result(kind, event_id="e1", won=None):
    return {"type": "prediction-result", "data": {"prediction": {
        "event_id": event_id, "result": {"type": kind, "points_won": won},
    }}}


@pytest.mark.asyncio
@pytest.mark.parametrize(("message", "line"), [
    (result("WIN", won=120), ("bet_won", {"points": 120, "channel": "A", "title": "Who wins?"})),
    (result("LOSE"), ("bet_lost", {"channel": "A", "title": "Who wins?"})),
    (result("REFUND"), ("bet_refunded", {"channel": "A", "title": "Who wins?"})),
])
async def test_results_of_placed_bets_reach_the_points_log(message, line):
    svc, tw, *_ = setup(reply=BET_OK)
    await svc.events.predictions.process_event(1, event())
    await settle()
    tw.gui.points.log.reset_mock()
    await svc.events.predictions.process_result(42, message)
    await svc.events.predictions.process_result(42, message)  # once
    tw.gui.points.log.assert_called_once_with(line[0], **line[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    result("WIN", event_id="other", won=5), result("WIN", won=None), result("DRAW"), None,
    {"type": "prediction-result", "data": {"prediction": {"event_id": "e1"}}},
    {"type": "prediction-made", "data": result("WIN", won=5)["data"]},
])
async def test_other_results_are_ignored(message):
    svc, tw, *_ = setup(reply=BET_OK)
    await svc.events.predictions.process_event(1, event())
    await settle()
    tw.gui.points.log.reset_mock()
    await svc.events.predictions.process_result(42, message)
    tw.gui.points.log.assert_not_called()


@pytest.mark.asyncio
async def test_stop_cancels_pending_bets_and_a_new_run_can_bet_on_the_same_open_event():
    svc, tw, *_ = setup(reply=BET_OK, prediction_delay_seconds=1)
    await svc.events.predictions.process_event(1, event(window=2, ago=0.95))
    svc.stop()
    await asyncio.sleep(0.2)
    assert sent(tw) == []
    svc._task = MagicMock(done=lambda: False)
    await svc.events.predictions.process_event(1, event(window=2, ago=0.95))
    await asyncio.sleep(0.2)
    assert len(sent(tw)) == 1


def test_account_reset_forgets_handled_ids():
    svc, *_ = setup()
    svc.events._raids["r"] = svc.events._moments["m"] = svc.events.predictions._handled["e"] = None
    svc.reset()
    assert not svc.events._raids and not svc.events._moments and not svc.events.predictions._handled


# --- bet log ---


def logged_bet(svc, event_id="e1", user_id=42, stake=100):
    """A bet record of channel a sent before a restart, its result not yet in."""
    return svc.bet_log.sending(
        event_id=event_id, user_id=user_id, channel_id=1, login="a", channel="A", title="Who wins?",
        outcome="T1", stake=stake, odds=2.0,
    )


def changed(tw):
    return [c.args[0] for c in tw.gui.points.bet_changed.call_args_list]


@pytest.mark.asyncio
async def test_the_record_is_written_before_the_mutation_is_sent():
    svc, tw, *_ = setup(reply=BET_OK)
    preds = svc.events.predictions
    seen = []

    async def gql(op):
        seen.append((svc.bet_log.has("e1"), "e1" in preds._placed, len(changed(tw))))
        return BET_OK

    tw.gql_request.side_effect = gql
    await preds.process_event(1, event())
    await settle()
    assert seen == [(True, True, 1)]


@pytest.mark.asyncio
async def test_no_bet_when_the_record_cannot_be_written():
    svc, tw, *_ = setup(reply=BET_OK)
    svc.bet_log.sending = MagicMock(return_value=None)
    preds = svc.events.predictions
    await preds.process_event(1, event())
    await settle()
    assert sent(tw) == [] and "e1" in preds._handled and "e1" not in preds._placed
    tw.gui.points.log.assert_called_once_with("bet_not_recorded", channel="A", title="Who wins?")
    tw.gui.points.bet_changed.assert_not_called()


@pytest.mark.asyncio
async def test_a_logged_event_gets_no_timer():
    svc, tw, *_ = setup(reply=BET_OK)
    logged_bet(svc)
    preds = svc.events.predictions
    await preds.process_event(1, event())
    assert preds._timers == {} and "e1" in preds._handled
    preds._latest["e1"] = (tw.channels[1], event()["data"]["event"])
    await preds.bet("e1")
    assert sent(tw) == []


@pytest.mark.asyncio
async def test_a_cancel_during_send_still_blocks_a_second_bet(tmp_path):
    svc, tw, *_ = setup()
    svc.bet_log = idle_mod.BetLog(tmp_path / "bets.jsonl")

    async def cancelled(op):
        raise asyncio.CancelledError

    tw.gql_request.side_effect = cancelled
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert tw.gql_request.await_count == 1
    # a restart: a new service over the same file
    again, tw2, *_ = setup(reply=BET_OK)
    again.bet_log = idle_mod.BetLog(tmp_path / "bets.jsonl")
    await again.events.predictions.process_event(1, event())
    await settle()
    assert sent(tw2) == [] and again.bet_log.has_pending(42)


@pytest.mark.asyncio
async def test_accepted_bet_is_marked_placed():
    svc, tw, *_ = setup(reply=BET_OK, prediction_strategy="most_voted")
    await svc.events.predictions.process_event(1, event())
    await settle()
    [record] = svc.bet_log.entries(42)
    assert (record["status"], record["stake"], record["outcome"], record["odds"]) == ("placed", 50, "T1", 2.0)
    assert (record["channel_id"], record["login"], record["channel"], record["title"]) == (1, "a", "A", "Who wins?")
    assert [r["status"] for r in changed(tw)] == ["sending", "placed"]
    assert all("user_id" not in r for r in changed(tw))


@pytest.mark.asyncio
async def test_unknown_reply_stays_unconfirmed():
    svc, tw, *_ = setup()
    fail_after_sending(tw, TimeoutError())
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert [r["status"] for r in svc.bet_log.entries(42)] == ["sending"]
    assert [r["status"] for r in changed(tw)] == ["sending"]


@pytest.mark.asyncio
async def test_refused_bet_is_hidden_and_a_late_result_counts():
    svc, tw, *_ = setup(reply={"data": {"makePrediction": {"prediction": None, "error": {"code": "X"}}}})
    preds = svc.events.predictions
    await preds.process_event(1, event())
    await settle()
    assert svc.bet_log.entries(42) == [] and [r["status"] for r in changed(tw)] == ["sending", "refused"]
    assert preds.open_bets  # the result topic stays for a refused bet
    tw.gui.points.log.reset_mock()
    await preds.process_result(42, result("WIN", won=120))
    await preds.process_result(42, result("WIN", won=120))
    tw.gui.points.log.assert_called_once_with("bet_won", points=120, channel="A", title="Who wins?")
    assert svc.history.channels[1]["bets"]["won"] == 1
    assert svc.bet_log.entries(42)[0]["status"] == "placed"


@pytest.mark.asyncio
async def test_result_updates_history_and_the_points_log_once():
    svc, tw, *_ = setup(reply=BET_OK)
    preds = svc.events.predictions
    await preds.process_event(1, event())
    await settle()
    svc.history.bet = MagicMock()
    tw.gui.points.log.reset_mock()
    await preds.process_result(42, result("LOSE"))
    await preds.process_result(42, result("LOSE"))
    svc.history.bet.assert_called_once_with(1, "a", "LOSE", 0, 50)
    assert logged(tw) == ["bet_lost"]
    assert changed(tw)[-1]["result"] == "LOSE" and changed(tw)[-1]["net"] == -50


@pytest.mark.asyncio
@pytest.mark.parametrize(("owner", "kept"), [(42, True), (7, False)])
async def test_after_restart_a_pending_bet_keeps_the_result_topic(owner, kept):
    svc, tw, a, b = setup()
    a.online = b.online = False
    logged_bet(svc, user_id=owner)
    preds = svc.events.predictions
    assert preds._placed == {} and preds.open_bets is kept
    svc.events.sync()
    assert ("predictions-user-v1.42" in subscribed(tw)) is kept


def test_account_change_blanks_the_bet_list():
    svc, tw, *_ = setup()
    svc.reset()
    tw.gui.points.refresh_bets.assert_called_once_with()


@pytest.mark.asyncio
async def test_the_new_accounts_bets_are_sent_right_after_login(tmp_path, monkeypatch):
    client = miner(tmp_path, monkeypatch)
    assert client.idle_watch.bet_log.sending(
        event_id="e", user_id=42, channel_id=1, login="a", channel="A", title="t", outcome="o", stake=10, odds=None,
    ) is not None
    assert (tmp_path / "bets.jsonl").exists()
    calls = []
    client._ensure_api_clients = MagicMock()
    client.get_auth = AsyncMock(side_effect=lambda: calls.append("auth") or SimpleNamespace(user_id=42))
    client.gui.points.refresh_bets = MagicMock(side_effect=lambda: calls.append("bets"))
    client.websocket.start = AsyncMock(side_effect=ExitRequest())
    with pytest.raises(ExitRequest):
        await client._run()
    assert calls == ["auth", "bets"]


@pytest.mark.asyncio
async def test_no_logged_in_user_means_no_bet():
    svc, tw, *_ = setup(reply=BET_OK)
    tw.logged_in_user_id = lambda: None
    svc.bet_log.sending = MagicMock()
    await svc.events.predictions.process_event(1, event())
    await settle()
    svc.bet_log.sending.assert_not_called()
    assert sent(tw) == []


@pytest.mark.asyncio
async def test_a_result_is_saved_at_once():
    svc, tw, *_ = setup()
    logged_bet(svc)
    order = MagicMock()
    svc.history.bet = order.bet
    svc.save_history = order.save
    await svc.events.predictions.process_result(42, result("WIN", won=250))
    assert [c[0] for c in order.mock_calls] == ["bet", "save"]


@pytest.mark.asyncio
async def test_a_result_after_restart_is_counted():
    svc, tw, *_ = setup()
    logged_bet(svc)
    svc.bet_log.confirmed("e1")
    svc.history.bet = MagicMock()
    await svc.events.predictions.process_result(42, result("WIN", won=250))
    svc.history.bet.assert_called_once_with(1, "a", "WIN", 250, 100)
    tw.gui.points.log.assert_called_once_with("bet_won", points=250, channel="A", title="Who wins?")
    assert changed(tw)[-1]["net"] == 150


@pytest.mark.asyncio
async def test_a_result_for_another_accounts_record_is_ignored():
    svc, tw, *_ = setup()
    logged_bet(svc, user_id=2)
    svc.history.bet = MagicMock()
    await svc.events.predictions.process_result(42, result("WIN", won=250))
    svc.history.bet.assert_not_called()
    tw.gui.points.log.assert_not_called()
    assert svc.bet_log.has_pending(2)


@pytest.mark.asyncio
async def test_a_result_ends_the_open_bet():
    svc, tw, *_ = setup(reply=BET_OK)
    preds = svc.events.predictions
    await preds.process_event(1, event())
    await settle()
    assert "e1" in preds._placed and preds.open_bets
    await preds.process_result(42, result("REFUND"))
    assert "e1" not in preds._placed and not preds.open_bets


@pytest.mark.asyncio
async def test_a_win_without_an_int_payout_is_ignored():
    svc, tw, *_ = setup()
    logged_bet(svc)
    svc.bet_log.ended = MagicMock(wraps=svc.bet_log.ended)
    await svc.events.predictions.process_result(42, result("WIN", won=None))
    svc.bet_log.ended.assert_not_called()
    assert svc.bet_log.has_pending(42) and svc.bet_log.entries(42)[0]["result"] is None


@pytest.mark.parametrize(("reply", "code"), [
    ({"data": {"f": {"error": None}}}, None),
    ({"data": {"f": {"prediction": {"id": "p"}}}}, None),  # no error key
    ({"data": {"f": {"error": {}}}}, "unknown"),  # an empty error is still an error
    ({"data": {"f": {"error": {"code": ""}}}}, "unknown"),
    ({"data": {"f": {"error": {"code": "X"}}}}, "X"),
    ({"data": {"f": {"error": "X"}}}, "unknown"),
    ({"data": {"f": {"error": False}}}, "unknown"),
    ({"data": {"f": {"error": []}}}, "unknown"),
    ({"data": {"f": None}}, "unknown"),
    ({"data": {"f": []}}, "unknown"),
    ({"data": {}}, "unknown"),
    ({}, "unknown"),
    ([], "unknown"),
    (None, "unknown"),
])
def test_error_code(reply, code):
    assert points_common.error_code(reply, "f") == code


def test_handled_ids_are_bounded():
    store = {}
    for i in range(points_common.EVENTS_KEPT + 5):
        points_common.remember(store, str(i))
    assert len(store) == points_common.EVENTS_KEPT and "0" not in store and str(points_common.EVENTS_KEPT + 4) in store


# --- chat presence ---


TOKEN = "s3cr3t-token-value"


def text(data):
    return aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, data, None)


CLOSED = aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)


class FakeChat:
    """An IRC websocket that answers with the given messages, then closes."""

    def __init__(self, messages):
        self.messages = list(messages)
        self.sent = []

    async def send_str(self, data):
        self.sent.append(data)

    async def receive(self, timeout=None):
        return self.messages.pop(0) if self.messages else CLOSED

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def chat_setup(connections, *, login="me"):
    svc, tw, a, b = setup()
    svc.gql = AsyncMock(return_value={"data": {"currentUser": {"login": login}}})
    tw.get_auth = AsyncMock(return_value=SimpleNamespace(access_token=TOKEN))
    session = SimpleNamespace(ws_connect=MagicMock(side_effect=connections))
    tw.get_session = AsyncMock(return_value=session)
    return svc, tw, a, b, session, ChatPresence(tw, svc)


WELCOME = ":tmi.twitch.tv 001 me :Welcome\r\n:me!me.tmi.twitch.tv JOIN #a\r\nPING :tmi.twitch.tv"


@pytest.mark.asyncio
async def test_chat_joins_answers_ping_and_never_sends_a_message(caplog):
    ws = FakeChat([text(WELCOME), text("PING :tmi.twitch.tv\r\n")])
    svc, tw, a, _, session, chat = chat_setup([ws])
    with caplog.at_level(logging.DEBUG):
        assert await chat._session(a) is True
    assert ws.sent == [f"PASS oauth:{TOKEN}", "NICK me", "JOIN #a", "PONG :tmi.twitch.tv", "PONG :tmi.twitch.tv"]
    assert not any(line.startswith(("PRIVMSG", "PART")) for line in ws.sent)
    assert session.ws_connect.call_args.args == ("wss://irc-ws.chat.twitch.tv:443",)
    tw.gui.points.log.assert_called_once_with("chat_joined", channel="A")
    assert TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_chat_reconnects_with_backoff_and_never_logs_the_token(monkeypatch, caplog):
    sleeps = []

    async def fast_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(chat_mod.asyncio, "sleep", fast_sleep)
    error = aiohttp.ClientConnectionError(f"refused for oauth:{TOKEN}")
    login_error = MinerException(f"auth failed {TOKEN}")
    svc, tw, a, _, session, chat = chat_setup([error, login_error, FakeChat([text(WELCOME)]), RuntimeError("closed")])
    with caplog.at_level(logging.DEBUG):
        await chat._run(a)
    assert session.ws_connect.call_count == 4
    assert all(0 < s <= chat_mod.CHAT_BACKOFF_MAX for s in sleeps) and len(sleeps) == 3
    assert "ClientConnectionError" in caplog.text and "MinerException" in caplog.text
    assert TOKEN not in caplog.text
    assert logged(tw) == ["chat_joined", "chat_left"]


@pytest.mark.asyncio
async def test_chat_backoff_starts_over_only_after_a_stable_connection(monkeypatch):
    sleeps, clock = [], [0.0]

    async def fast_sleep(delay):
        sleeps.append(delay)

    class Held(FakeChat):
        """Stays up for the given seconds, then closes."""

        def __init__(self, seconds):
            super().__init__([text(WELCOME)])
            self.seconds = seconds

        async def receive(self, timeout=None):
            if self.messages:
                return self.messages.pop(0)
            clock[0] += self.seconds
            return CLOSED

    monkeypatch.setattr(chat_mod.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(chat_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr("src.utils.backoff.random.uniform", lambda a, b: 1)  # no variance
    stable = chat_mod.CHAT_STABLE_SECONDS
    # joins that drop at once (also after 59 s) keep the wait growing; one that stayed up 60 s starts it over
    svc, tw, a, _, session, chat = chat_setup([Held(0), Held(0), Held(stable - 1), Held(stable), Held(0), RuntimeError()])
    await chat._run(a)
    assert sleeps == [1, 2, 4, 1, 2]


@pytest.mark.asyncio
async def test_chat_refused_login_is_not_retried_until_the_account_token_or_setting_changes(monkeypatch, caplog):
    sleeps = []

    async def fast_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(chat_mod.asyncio, "sleep", fast_sleep)
    notice = ":tmi.twitch.tv NOTICE * :Login authentication failed"
    svc, tw, a, _, session, chat = chat_setup([FakeChat([text(notice)]) for _ in range(4)])
    with caplog.at_level(logging.DEBUG):
        await chat._run(a)
        assert session.ws_connect.call_count == 1 and sleeps == []
        assert "refused the login" in caplog.text and TOKEN not in caplog.text and "NOTICE" not in caplog.text
        await chat._run(a)  # the next tick: the same account and token are not sent again
        chat.follow(None)  # a switch or pause with the option still on keeps the refusal
        await chat._run(a)
        assert session.ws_connect.call_count == 1
        tw.get_auth.return_value = SimpleNamespace(access_token="renewed-token")
        await chat._run(a)  # a new token
        assert session.ws_connect.call_count == 2
        await chat._run(a)  # refused again: blocked with the new token too
        assert session.ws_connect.call_count == 2
        chat.settings_changed()  # another option saved, join_chat still on: still blocked
        tw.settings.join_chat = False
        chat.follow(None)  # a tick with the option off does not clear it; the save does
        tw.settings.join_chat = True
        await chat._run(a)
        assert session.ws_connect.call_count == 2
        tw.settings.join_chat = False
        chat.settings_changed()  # the save that turned it off
        tw.settings.join_chat = True
        await chat._run(a)
        assert session.ws_connect.call_count == 3
        chat.reset()  # an account change
        await chat._run(a)
        assert session.ws_connect.call_count == 4 and sleeps == []


@pytest.mark.asyncio
@pytest.mark.parametrize("loop", ["stopped", "running"])
async def test_saving_join_chat_off_and_on_clears_a_refused_login_without_a_tick(loop):
    # the settings save path itself, while drops are mined (no loop) or within one tick of a running loop
    notice = ":tmi.twitch.tv NOTICE * :Login authentication failed"
    svc, tw, a, _, session, chat = chat_setup([FakeChat([text(notice)]), FakeChat([])])
    svc._chat = chat
    assert await chat._session(a) is False
    svc._task = None if loop == "stopped" else svc._task
    client = SimpleNamespace(
        idle_watch=svc, gui=tw.gui, _state_change=MagicMock(), _side_watch_step=MagicMock(),
        _state=State.CHANNEL_SWITCH if loop == "stopped" else State.IDLE,
    )
    tw.settings.save = MagicMock()
    manager = SettingsManager(
        SimpleNamespace(emit=AsyncMock()), tw.settings, MagicMock(),
        on_idle_channels_change=lambda: Twitch.idle_channels_changed(client),
    )
    manager.update_settings({"prediction_percent": 7})  # another option: the refusal stays
    assert await chat._session(a) is False and session.ws_connect.call_count == 1
    manager.update_settings({"join_chat": False})
    manager.update_settings({"join_chat": True})
    assert await chat._session(a) is True and session.ws_connect.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["notice", "shutdown", "closed", "lost"])
async def test_every_end_of_a_joined_session_leaves_the_chat(monkeypatch, end):
    async def fast_sleep(delay):
        if end in ("closed", "lost"):
            chat._service.watched = None  # no longer wanted: _run ends after the wait

    monkeypatch.setattr(chat_mod.asyncio, "sleep", fast_sleep)

    class Ending(FakeChat):
        async def receive(self, timeout=None):
            if self.messages:
                return self.messages.pop(0)
            if end == "notice":
                return text(":tmi.twitch.tv NOTICE * :Login unsuccessful")
            if end == "shutdown":
                raise RuntimeError("Session is closed")
            if end == "lost":
                raise aiohttp.ClientConnectionError()
            return CLOSED

    svc, tw, a, _, session, chat = chat_setup([Ending([text(WELCOME)])])
    await chat._run(a)
    assert logged(tw) == ["chat_joined", "chat_left"] and chat._joined is False
    tw.gui.points.log.assert_called_with("chat_left", channel="A")


@pytest.mark.asyncio
async def test_chat_backoff_is_bounded(monkeypatch):
    sleeps = []

    async def fast_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(chat_mod.asyncio, "sleep", fast_sleep)
    svc, tw, a, _, session, chat = chat_setup([aiohttp.ClientConnectionError()] * 15 + [RuntimeError()])
    await chat._run(a)
    assert max(sleeps) == chat_mod.CHAT_BACKOFF_MAX


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["off", "not watched", "paused", "can_watch"])
async def test_chat_does_not_connect_when_not_wanted(case):
    svc, tw, a, b, session, chat = chat_setup([FakeChat([])])
    tw.settings.join_chat = case != "off"
    svc.watched = b if case == "not watched" else a
    svc.points_paused = case == "paused"
    tw.can_watch.return_value = case == "can_watch"
    await chat._run(a)
    session.ws_connect.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("login", [None, "", "Me", "me\r\nPRIVMSG #a :hi", "x" * 26])
async def test_chat_needs_a_valid_account_login(login):
    svc, tw, a, _, session, chat = chat_setup([FakeChat([])], login=login)
    assert await chat._session(a) is True  # retried with the backoff, like a lost connection
    session.ws_connect.assert_not_called()


@pytest.mark.asyncio
async def test_chat_reads_the_login_once_per_account():
    svc, tw, a, _, session, chat = chat_setup([FakeChat([]), FakeChat([])])
    await chat._session(a)
    await chat._session(a)
    svc.gql.assert_awaited_once()
    chat.reset()
    await chat._account_login()
    assert svc.gql.await_count == 2


@pytest.mark.asyncio
async def test_chat_follow_leaves_on_switch_and_stop():
    hold = asyncio.Event()

    class HeldChat(FakeChat):
        async def receive(self, timeout=None):
            if self.messages:
                return self.messages.pop(0)
            await hold.wait()
            return CLOSED

    svc, tw, a, b, session, chat = chat_setup([HeldChat([text(WELCOME)]), HeldChat([])])
    chat.follow(a)
    await settle()
    first = chat._task
    chat.follow(a)  # same channel: kept
    assert chat._task is first
    svc.watched = b
    chat.follow(b)
    await settle()
    assert first.cancelled()
    assert logged(tw) == ["chat_joined", "chat_left"]
    tw.gui.points.log.assert_called_with("chat_left", channel="A")
    chat.follow(None)
    await settle()
    assert chat._task is None and session.ws_connect.call_count == 2


@pytest.mark.asyncio
async def test_chat_keeps_the_connection_for_a_retracked_channel_object():
    # a channel reload builds new Channel objects: the same id is the same chat
    hold = asyncio.Event()

    class HeldChat(FakeChat):
        async def receive(self, timeout=None):
            if self.messages:
                return self.messages.pop(0)
            await hold.wait()
            return CLOSED

    svc, tw, a, _, session, chat = chat_setup([HeldChat([text(WELCOME)]), HeldChat([])])
    chat.follow(a)
    await settle()
    first = chat._task
    a2 = chan(1, "a")
    svc.watched = a2
    chat.follow(a2)
    await settle()
    assert chat._task is first and not first.done()
    assert chat._channel is a2
    assert chat._wanted(a) and chat._wanted(a2)
    assert session.ws_connect.call_count == 1 and logged(tw) == ["chat_joined"]
    chat.leave()
    await settle()


@pytest.mark.asyncio
async def test_failing_tick_without_a_pick_leaves_the_chat(monkeypatch):
    svc, tw, *_ = setup()
    svc.watched = None
    svc._chat = MagicMock()
    ticks = 0

    async def failing_tick():
        nonlocal ticks
        ticks += 1
        if ticks > 1:
            raise asyncio.CancelledError
        raise RuntimeError("bad tick")

    monkeypatch.setattr(svc, "_tick", failing_tick)
    monkeypatch.setattr(svc, "allowed", lambda: True)
    monkeypatch.setattr(idle_mod, "IDLE_TICK_SECONDS", 0)
    with pytest.raises(asyncio.CancelledError):
        await svc._loop()
    svc._chat.follow.assert_called_with(None)


@pytest.mark.asyncio
async def test_stop_leaves_the_chat():
    svc, *_ = setup()
    svc._chat = MagicMock()
    svc.stop()
    svc._chat.leave.assert_called_once()


# --- prediction options: filters, fixed option, timing ---


def refusal(preds, tw, message):
    channel, ev = tw.channels[1], message["data"]["event"]
    return preds._refusal(channel, ev)


@pytest.mark.parametrize(("options", "pairs", "balance", "expected"), [
    ({"prediction_min_balance": 1000}, ((10, 1), (20, 1)), 1000, "ok"),
    ({"prediction_min_balance": 1001}, ((10, 1), (20, 1)), 1000, "balance below minimum"),
    ({"prediction_min_voters": 30}, ((10, 1), (20, 1)), 1000, "ok"),
    ({"prediction_min_voters": 31}, ((10, 1), (20, 1)), 1000, "too few voters"),
    ({"prediction_min_voters": 0}, ((0, 0), (0, 0)), 1000, "ok"),  # no voters, no minimum
    ({"prediction_min_voters": 1}, ((0, 0), (0, 0)), 1000, "too few voters"),
    # odds of the chosen outcome (most_voted: the first) after the stake of 50: (150 + 50) / (50 + 50) = 2
    ({"prediction_min_odds": 2}, ((10, 50), (5, 100)), 1000, "ok"),  # exactly the minimum
    ({"prediction_min_odds": 2.01}, ((10, 50), (5, 100)), 1000, "odds below minimum"),
    ({"prediction_min_odds": 1.0}, ((10, 100), (5, 0)), 1000, "ok"),  # 1.0 never blocks
    ({"prediction_min_odds": 1.0}, ((10, 0), (5, 0)), 1000, "ok"),
    ({"prediction_min_odds": 3}, ((10, 0), (5, 100)), 1000, "ok"),  # no points on the choice: 150 / 50
    ({"prediction_min_odds": 50}, ((10, 0), (5, 100)), 1000, "odds below minimum"),
    ({"prediction_min_odds": 1.5}, ((10, 0), (5, 0)), 1000, "odds below minimum"),  # no points at all: 50 / 50
    ({"prediction_min_odds": 1.5}, ((10, 100), (5, 0)), 1000, "odds below minimum"),  # 150 / 150
    ({"prediction_strategy": "fixed", "prediction_fixed_option": 2}, ((10, 1), (20, 1)), 1000, "ok"),
    ({"prediction_strategy": "fixed", "prediction_fixed_option": 3}, ((10, 1), (20, 1)), 1000, "option 3 not offered"),
    ({"prediction_strategy": "fixed", "prediction_fixed_option": 1}, ((10, 1),), 1000, "fewer than two outcomes"),
])
@pytest.mark.asyncio
async def test_prediction_filters_and_fixed_option(options, pairs, balance, expected):
    svc, tw, *_ = setup(reply=BET_OK, **{"prediction_strategy": "most_voted"} | options)
    svc.balances[1] = balance
    result = refusal(svc.events.predictions, tw, event(window=600, ago=0, pairs=pairs))
    assert (result if isinstance(result, str) else "ok") == expected


@pytest.mark.asyncio
async def test_fixed_option_picks_the_outcome_by_position_not_by_counts():
    svc, tw, *_ = setup(reply=BET_OK, prediction_strategy="fixed", prediction_fixed_option=2)
    outcome_id, index, *_ = refusal(svc.events.predictions, tw, event(window=600, ago=0, pairs=((99, 99), (1, 1), (50, 50))))
    assert (outcome_id, index) == ("o1", 1)


@pytest.mark.parametrize(("percent", "chosen", "expected"), [
    (10, 200, 20),  # 10% of the 200 points already on the chosen outcome
    (10, 50, "stake above the pool share"),  # cap 5
    (10, 0, "stake above the pool share"),  # an empty outcome: cap 0, no error
    (10, True, "stake above the pool share"),  # a bad count is 0
    (10, -5, "stake above the pool share"),
    (0, 200, 1000),  # off: the plain stake
    (100, 500, 500),
    (100, 5000, 1000),  # the cap never raises the stake
])
@pytest.mark.asyncio
async def test_pool_share_caps_the_stake(percent, chosen, expected):
    svc, tw, *_ = setup(reply=BET_OK, prediction_strategy="most_voted", prediction_max_pool_percent=percent)
    svc.balances[1] = 100_000  # 5% is 5000, max_points 1000
    message = event(window=600, ago=0, pairs=((10, 0), (5, 100)))
    message["data"]["event"]["outcomes"][0]["total_points"] = chosen
    result = refusal(svc.events.predictions, tw, message)
    assert (result if isinstance(result, str) else result[2]) == expected


@pytest.mark.asyncio
async def test_pool_share_is_checked_after_the_outcome_and_before_the_odds():
    # the uncapped stake and the choice come first: one outcome is "fewer than two outcomes", not a pool reason
    svc, tw, *_ = setup(reply=BET_OK, prediction_strategy="most_voted", prediction_max_pool_percent=10)
    preds = svc.events.predictions
    assert refusal(preds, tw, event(window=600, ago=0, pairs=((10, 0),))) == "fewer than two outcomes"
    # the odds use the capped stake: 20 on 200 of 300 gives (300 + 20) / (200 + 20) = 1.45
    svc.balances[1] = 100_000
    tw.settings.prediction_min_odds = 1.46
    assert refusal(preds, tw, event(window=600, ago=0, pairs=((10, 200), (5, 100)))) == "odds below minimum"
    tw.settings.prediction_min_odds = 1.45
    assert refusal(preds, tw, event(window=600, ago=0, pairs=((10, 200), (5, 100))))[2] == 20


@pytest.mark.parametrize(("pairs", "odds"), [
    (((1, 50), (1, 100)), 3.0), (((1, 0), (1, 100)), math.inf), (((1, 0), (1, 0)), None),
])
def test_odds_without_stake_match_the_old_formula(pairs, odds):
    assert PredictionStrategy.odds(outcomes(*pairs), 0) == odds


@pytest.mark.parametrize(("pairs", "stake", "odds"), [
    (((1, 50), (1, 100)), 50, 2.0), (((1, 0), (1, 100)), 50, 3.0), (((1, 0), (1, 0)), 50, 1.0),
    (((1, 1), (1, 1)), 50, 52 / 51),
])
def test_odds_count_the_own_stake(pairs, stake, odds):
    assert PredictionStrategy.odds(outcomes(*pairs), 0, stake) == pytest.approx(odds)


@pytest.mark.asyncio
async def test_placed_bet_logs_odds_and_pool(caplog):
    # most_voted picks o1 (50 of 150 points); the stake is 50: (150 + 50) / (50 + 50) = 2
    svc, tw, *_ = setup(reply=BET_OK, prediction_strategy="most_voted")
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        await svc.events.predictions.process_event(1, event())
        await settle()
    assert "Bet 50 points on A at odds 2.00 (pool 150)" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("message", "line"), [
    (result("WIN", won=120), "ended: WIN (stake 50, won 120)"),
    (result("LOSE"), "ended: LOSE (stake 50, won 0)"),
    (result("REFUND"), "ended: REFUND (stake 50, won 0)"),
])
async def test_result_line_carries_stake_and_payout(caplog, message, line):
    svc, tw, *_ = setup(reply=BET_OK)
    await svc.events.predictions.process_event(1, event())
    await settle()
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        await svc.events.predictions.process_result(42, message)
    assert f"Prediction on A {line}" in caplog.text


@pytest.mark.asyncio
async def test_a_filter_refusal_logs_a_skip_and_sends_nothing():
    svc, tw, *_ = setup(reply=BET_OK, prediction_min_voters=500)
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert sent(tw) == [] and logged(tw) == ["bet_skipped"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("timing", "extra", "ago", "window"), [
    ("before_close", {"prediction_delay_seconds": 1}, 0.95, 2),
    ("after_open", {"prediction_delay_seconds": 1}, 0.95, 60),
    ("percent", {"prediction_timer_percent": 50}, 0.95, 2),
])
async def test_every_timing_mode_sends_one_bet(timing, extra, ago, window):
    svc, tw, *_ = setup(reply=BET_OK, prediction_timing=timing, **extra)
    preds = svc.events.predictions
    await preds.process_event(1, event(window=window, ago=ago))
    await preds.process_event(1, event(window=window, ago=ago))  # more updates: one timer
    assert len(preds._timers) == 1
    await asyncio.sleep(0.3)
    await preds.process_event(1, event(window=window, ago=ago))
    await preds.bet("e1")  # a second fire of the timer
    await preds.bet("e1")
    assert len(sent(tw)) == 1 and logged(tw) == ["bet_placed"]


@pytest.mark.asyncio
async def test_a_settings_change_does_not_move_an_armed_timer():
    svc, tw, *_ = setup(reply=BET_OK, prediction_timing="after_open", prediction_delay_seconds=30)
    preds = svc.events.predictions
    await preds.process_event(1, event(window=120, ago=0))
    tw.settings.prediction_delay_seconds = 0
    tw.settings.prediction_timing = "before_close"
    await preds.process_event(1, event(window=120, ago=0))
    await asyncio.sleep(0.2)
    assert sent(tw) == [] and "e1" in preds._timers
    preds.clear()


# --- points history ---


def earned(channel_id, reason, total, balance):
    return {"type": "points-earned", "data": {
        "channel_id": str(channel_id), "point_gain": {"reason_code": reason, "total_points": total},
        "balance": {"balance": balance},
    }}


@pytest.mark.asyncio
async def test_points_earned_on_a_listed_channel_records_a_sample_and_a_gain():
    svc, tw, a, b = setup()
    await svc.process_points(42, earned(2, "RAID", 250, 1250))
    entry = svc.history.channels[2]
    assert entry["login"] == "b" and entry["samples"][-1][1] == 1250
    assert entry["gains"]["raid"] == 250


@pytest.mark.asyncio
async def test_points_earned_on_an_unlisted_channel_records_nothing():
    svc, tw, a, b = setup()
    await svc.process_points(42, earned(9, "WATCH", 10, 500))
    assert svc.history.channels == {}


@pytest.mark.asyncio
async def test_without_listed_channels_no_history_file_is_written(tmp_path):
    svc, tw, *_ = setup()
    svc._task = None
    path = tmp_path / "points_history.json"
    svc.history = PointsHistory(path)
    tw.settings.idle_channels = []
    await svc.process_points(42, earned(1, "WATCH", 10, 500))
    svc.save_history()
    assert list(tmp_path.iterdir()) == []
    # the last channel left the list: its history goes with the next gain, as before
    tw.settings.idle_channels = ["a"]
    await svc.process_points(42, earned(1, "WATCH", 10, 500))
    assert svc.history.channels
    tw.settings.idle_channels = []
    await svc.process_points(42, earned(1, "WATCH", 10, 510))
    assert svc.history.channels == {}
    # on disk too, although the last write was seconds ago
    assert json.loads(path.read_text(encoding="utf8"))["channels"] == {}


@pytest.mark.asyncio
async def test_a_placed_bets_result_is_recorded_and_a_foreign_one_is_not():
    svc, tw, *_ = setup(reply=BET_OK)
    await svc.events.predictions.process_event(1, event())
    await settle()
    stake = next(c.kwargs["points"] for c in tw.gui.points.log.call_args_list if c.args == ("bet_placed",))
    await svc.events.predictions.process_result(42, result("WIN", won=120))
    await svc.events.predictions.process_result(42, result("WIN", event_id="other", won=5))
    entry = svc.history.channels[1]
    assert entry["bets"] == {"won": 1, "lost": 0, "refunded": 0, "points_won": 120}
    assert stake > 0 and entry["gains"]["bet"] == 120 - stake


@pytest.mark.asyncio
async def test_a_lost_bet_records_minus_the_stake_and_its_payout_message_is_not_counted_twice():
    svc, tw, *_ = setup(reply=BET_OK)
    await svc.events.predictions.process_event(1, event())
    await settle()
    stake = next(c.kwargs["points"] for c in tw.gui.points.log.call_args_list if c.args == ("bet_placed",))
    await svc.events.predictions.process_result(42, result("LOSE"))
    assert svc.history.channels[1]["gains"]["bet"] == -stake
    # a points-earned message for a prediction payout adds to no category, only its balance sample
    tw.gui.status = MagicMock()  # a is watched: its balance reaches the status line
    await svc.process_points(42, earned(1, "PREDICTION", 300, 9999))
    entry = svc.history.channels[1]
    assert entry["gains"]["bet"] == -stake and entry["gains"]["other"] == 0 and entry["samples"][-1][1] == 9999


@pytest.mark.asyncio
async def test_a_balance_read_of_an_unlisted_channel_records_no_sample():
    svc, tw, a, b = setup()
    z = tw.channels[9]
    reply = {"data": {"community": {"channel": {"id": "9", "self": {"communityPoints": {"balance": 77, "availableClaim": None}}}}}}
    await svc.apply_points(z, reply)
    await svc.apply_points(b, {"data": {"community": {"channel": {"id": "2", "self": {"communityPoints": {"balance": 55, "availableClaim": None}}}}}})
    assert list(svc.history.channels) == [2] and svc.history.channels[2]["samples"][-1][1] == 55


# --- a request that waits in the queue ---


def held_client(tw):
    """A real GQLClient behind tw.gql_request whose auth check waits for the returned gate."""
    gate, bodies = asyncio.Event(), []

    class Auth:
        browser_active = False

        async def validate(self):
            await gate.wait()
            return self

        def headers(self, **_kwargs):
            return {}

    class Http:
        @contextlib.asynccontextmanager
        async def request(self, _method, _url, *, json, **_kwargs):
            bodies.append(json)
            yield SimpleNamespace(json=AsyncMock(return_value=BET_OK))

    tw.gql_request = GQLClient(Http(), Auth(), ClientType.WEB).request
    return gate, bodies


WITHDRAW = {
    "points paused": lambda svc, tw: setattr(svc, "points_paused", True),
    "option off": lambda svc, tw: [
        setattr(tw.settings, name, False) for name in ("predictions_enabled", "follow_raids", "claim_moments")
    ],
    "mining paused": lambda svc, tw: setattr(tw.is_mining_time, "return_value", False),
    "drops can use the channel": lambda svc, tw: setattr(tw.can_watch, "return_value", True),
    # the same guards hold again after the new login, so only the login itself can withdraw it
    "new login": lambda svc, tw: svc.reset(),
}


def start(svc, action):
    return {
        "bet": lambda: svc.events.predictions.process_event(1, event()),
        "raid": lambda: svc.events.process_raid(1, raid()),
        "moment": lambda: svc.events.process_moment(1, moment()),
    }[action]()


@pytest.mark.asyncio
@pytest.mark.parametrize("why", [None, *WITHDRAW])
@pytest.mark.parametrize("action", ["bet", "raid", "moment"])
async def test_an_action_waiting_in_the_queue_is_withdrawn_when_it_is_no_longer_allowed(action, why, caplog):
    svc, tw, *_ = setup()
    gate, bodies = held_client(tw)
    task = asyncio.create_task(start(svc, action))
    await settle()
    assert bodies == []
    if why is not None:
        WITHDRAW[why](svc, tw)
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        gate.set()
        await task
        await settle()
    assert len(bodies) == (why is None)
    if why is not None:
        # nothing was sent: no "may have been placed" and no failure in the points log
        assert logged(tw) == []
        assert "not sent" in caplog.text
        assert svc.events.predictions._placed == {}
        assert not svc.bet_log.has_pending(42) and svc.bet_log.entries(42) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["reload", "login takes too long"])
@pytest.mark.parametrize("action", ["bet", "raid", "moment"])
async def test_an_action_that_never_left_the_queue_can_still_run_on_a_later_message(action, why, monkeypatch):
    svc, tw, *_ = setup()
    gate, bodies = held_client(tw)
    if why == "login takes too long":
        monkeypatch.setattr("src.services.points_events.MUTATION_TIMEOUT", 0.01)
    task = asyncio.create_task(start(svc, action))
    await settle()
    await start(svc, action)  # Twitch repeats the message while the request waits
    if why == "reload":
        svc._task = None
        gate.set()
    else:
        await asyncio.sleep(0.05)
        gate.set()
    await task
    await settle()
    # not sent, and not reported as failed or maybe placed
    assert bodies == [] and logged(tw) == []
    assert not svc.bet_log.has("e1")
    svc._task = MagicMock(done=lambda: False)
    for _ in range(2):  # once only
        await start(svc, action)
        await settle()
    assert len(bodies) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["the account bet itself", "locked"])
async def test_a_queued_bet_is_not_sent_once_the_event_is_handled_otherwise(why):
    svc, tw, *_ = setup()
    preds = svc.events.predictions
    gate, bodies = held_client(tw)
    await preds.process_event(1, event())
    await settle()
    if why == "locked":
        await preds.process_event(1, event(status="LOCKED"))
    else:
        await preds.process_result(42, made())
    gate.set()
    await settle()
    await preds.process_event(1, event())  # and not on a later update either
    await settle()
    assert bodies == [] and logged(tw) == [] and preds._placed == {}


@pytest.mark.asyncio
async def test_a_bet_still_in_the_queue_at_shutdown_leaves_nothing_behind():
    svc, tw, *_ = setup()
    tw.gql_request.side_effect = ExitRequest
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert svc.events.predictions._placed == {} and logged(tw) == []


@pytest.mark.asyncio
async def test_a_queued_raid_is_not_joined_after_the_watch_moved_to_another_channel():
    svc, tw, _, b = setup()
    gate, bodies = held_client(tw)
    task = asyncio.create_task(start(svc, "raid"))
    await settle()
    svc.watched = tw._watching = b
    gate.set()
    await task
    assert bodies == [] and logged(tw) == []


@pytest.mark.asyncio
async def test_a_withdrawn_bet_is_not_placed_by_the_new_login_either():
    svc, tw, *_ = setup()
    gate, bodies = held_client(tw)
    await svc.events.predictions.process_event(1, event())
    await settle()
    svc.reset()
    svc.balances = {1: 1000}
    await svc.events.predictions.process_event(1, event())
    await settle()
    gate.set()
    await settle()
    await settle()
    # the bet log keeps the event: one bet at most, whatever the account
    assert bodies == [] and svc.events.predictions._placed == {}


# --- topic room for new channels ---


def test_event_topics_give_way_to_the_stream_topics_of_new_channels():
    svc, tw, *_ = setup()
    svc.events.sync()
    fill(tw, MAX_WEBSOCKETS * WS_TOPICS_LIMIT - len(ALL) - 2)
    assert not svc.events.make_room(2)
    assert subscribed(tw) >= ALL  # enough room: nothing changes
    assert svc.events.make_room(4)
    assert not subscribed(tw) & ALL
    tw.websocket.add_topics([WebsocketTopic("Channel", "StreamState", i, AsyncMock()) for i in range(1, 5)])
    svc.events.sync()  # what still fits comes back
    assert len(subscribed(tw) & ALL) == 4
