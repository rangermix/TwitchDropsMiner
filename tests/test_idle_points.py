"""Idle watch channel points: bonus claims, balance, streak detection."""

import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import src.services.idle_watch as idle_mod
from src.config import State
from src.config.constants import gql_dispatch_guard
from src.services.idle_points import POINTS_READ_SECONDS, PointsReader
from src.services.idle_watch import CLAIM_RETRIES, IdleWatchService, Visit


# the event features are off here; tests/test_points_events.py turns them on
POINTS_OPTIONS = {
    "idle_priority": "list", "idle_streak_first": True, "streak_recovery": True, "follow_raids": False,
    "predictions_enabled": False, "prediction_strategy": "smart", "prediction_percent": 5,
    "prediction_max_points": 1000, "prediction_max_pool_percent": 0, "prediction_min_balance": 0, "prediction_min_voters": 0,
    "prediction_min_odds": 1.0, "prediction_timing": "before_close", "prediction_delay_seconds": 6,
    "prediction_timer_percent": 50, "prediction_fixed_option": 1, "claim_moments": False, "join_chat": False,
    "idle_channel_options": {},
}


def chan(cid=123, name="A"):
    return SimpleNamespace(id=cid, name=name, login=name.lower(), online=True, banned=False)


CLAIM_OK = {"data": {"claimCommunityPoints": {"error": None, "claim": {"id": "x"}}}}


def setup(*, active=True, claim=True, watched=None, gql=None):
    watched = watched or chan()
    tw = SimpleNamespace(
        channels={watched.id: watched, 7: chan(7, "B")},
        settings=SimpleNamespace(**POINTS_OPTIONS, idle_channels=["a", "b"], claim_channel_points=claim),
        gql_request=gql or AsyncMock(return_value=CLAIM_OK),
        gui=SimpleNamespace(points=MagicMock(), status=MagicMock()),
        watching_channel=SimpleNamespace(get_with_default=lambda d: watched),
        can_watch=MagicMock(return_value=False),
        is_mining_time=MagicMock(return_value=True),
        logged_in_user_id=lambda: 1,
    )
    svc = IdleWatchService(tw)
    svc._task = MagicMock(done=lambda: not active)
    svc.poke = MagicMock()
    svc.watched = watched  # the loop's pick
    return svc, tw, watched


def claim_msg(claim_id="abc", channel_id="123"):
    return {"type": "claim-available", "data": {"claim": {"id": claim_id, "channel_id": channel_id}}}


def earned(reason, channel_id="123", balance=1510, gain=10):
    return {
        "type": "points-earned",
        "data": {
            "channel_id": channel_id,
            "point_gain": {"reason_code": reason, "total_points": gain},
            "balance": {"balance": balance, "channel_id": channel_id},
        },
    }


def sent(tw):
    return [c.args[0] for c in tw.gql_request.call_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["paused", "option off", "new login"])
async def test_a_queued_bonus_claim_is_withdrawn_when_it_is_no_longer_allowed(why):
    async def queued(op):
        assert op.dispatch_allowed()
        if why == "paused":
            svc.points_paused = True
        elif why == "option off":
            tw.settings.claim_channel_points = False
        else:
            svc._logins += 1
        gql_dispatch_guard(op)()

    svc, tw, _ = setup(gql=AsyncMock(side_effect=queued))
    await svc.process_points(1, claim_msg())
    tw.gql_request.assert_awaited_once()
    assert svc._claimed == set() and svc._claiming == set() and not svc._claim_failed
    tw.gui.points.log.assert_not_called()


@pytest.mark.asyncio
async def test_claim_on_the_watched_and_on_another_listed_channel():
    svc, tw, _ = setup()
    await svc.process_points(1, claim_msg(channel_id="7"))
    await svc.process_points(1, claim_msg(claim_id="def"))
    assert [op["variables"] for op in sent(tw)] == [
        {"input": {"claimID": "abc", "channelID": "7"}},
        {"input": {"claimID": "def", "channelID": "123"}},
    ]
    assert all(op["operationName"] == "ClaimCommunityPoints" for op in sent(tw))


@pytest.mark.asyncio
async def test_claim_ignored_when_not_idle():
    svc, tw, _ = setup(active=False)
    await svc.process_points(1, claim_msg())
    await svc.process_points(1, earned("WATCH_STREAK"))
    assert sent(tw) == []
    assert svc.balances == {}


@pytest.mark.asyncio
async def test_history_counts_gains_while_not_idle():
    # Twitch reports every gain of the account (drop mining, mining hours over, another device); the History
    # total must follow the balance, so a listed channel's gains count whether or not idle watching runs
    svc, tw, _ = setup(active=False)
    await svc.process_points(1, earned("WATCH", gain=10, balance=1510))
    await svc.process_points(1, earned("WATCH_STREAK", channel_id="7", gain=450, balance=900))
    await svc.process_points(1, earned("WATCH", channel_id="99", gain=10))  # not listed
    entries = svc.history.channels
    assert entries[123]["gains"]["watch"] == 10 and entries[123]["samples"][-1][1] == 1510
    assert entries[7]["gains"]["streak"] == 450 and 99 not in entries
    svc.poke.assert_not_called()  # acting (shares, visits) still needs idle watching
    tw.gui.points.log.assert_not_called()


@pytest.mark.asyncio
async def test_a_gain_before_idle_watching_starts_belongs_to_the_logged_in_account():
    svc, tw, _ = setup(active=False)
    await svc.process_points(1, earned("WATCH", gain=10))
    assert svc.history.account == 1  # set at once: without an account nothing would be saved
    svc, tw, _ = setup(active=False)
    svc.history.use_account(2)
    svc.history.gain(123, "a", "WATCH", 100)  # another account's file
    await svc.process_points(1, earned("WATCH", gain=10))
    assert svc.history.account == 1 and svc.history.channels[123]["gains"]["watch"] == 10
    tw.gui.points.refresh_history.assert_any_call(force=True)


@pytest.mark.asyncio
async def test_an_open_history_tab_follows_gains_while_not_idle():
    svc, tw, _ = setup(active=False)
    await svc.process_points(1, earned("WATCH", gain=10))
    tw.gui.points.refresh_history.assert_called()


@pytest.mark.asyncio
async def test_history_counts_a_listed_channel_that_is_not_tracked():
    # a channel cleanup at an inventory reload can drop the Channel; the history still knows its login
    svc, tw, _ = setup(active=False)
    svc.history.gain(55, "b", "WATCH", 10)
    del tw.channels[7]
    await svc.process_points(1, earned("WATCH", channel_id="55", gain=10, balance=300))
    assert svc.history.channels[55]["gains"]["watch"] == 20 and svc.history.channels[55]["samples"][-1][1] == 300
    svc.history.channels[55]["login"] = "gone"  # no longer listed
    await svc.process_points(1, earned("WATCH", channel_id="55", gain=10, balance=310))
    assert 55 not in svc.history.channels  # not counted, and the save drops an unlisted channel


@pytest.mark.asyncio
async def test_claim_respects_setting_and_dedupes():
    svc, tw, _ = setup(claim=False)
    await svc.process_points(1, claim_msg())
    assert sent(tw) == []
    svc, tw, _ = setup()
    await svc.process_points(1, claim_msg())
    await svc.process_points(1, claim_msg())
    assert len(sent(tw)) == 1


@pytest.mark.asyncio
async def test_points_earned_updates_balance_and_status():
    svc, tw, _ = setup()
    await svc.process_points(1, earned("WATCH"))
    assert svc.balances == {123: 1510}
    assert "1510" in tw.gui.status.update.call_args.args[0]
    assert "A" in tw.gui.status.update.call_args.args[0]
    tw.gui.status.update.reset_mock()
    await svc.process_points(1, earned("WATCH", channel_id="7", balance=5))
    assert svc.balances == {123: 1510, 7: 5}
    tw.gui.status.update.assert_not_called()
    await svc.process_points(1, earned("WATCH", channel_id="999", balance=5))
    assert 999 not in svc.balances


@pytest.mark.asyncio
async def test_streak_reason_ends_visit():
    svc, _, _ = setup()
    svc.visit = Visit(123, 10, 0.0)
    await svc.process_points(1, earned("WATCH_STREAK", channel_id="999"))
    assert not svc.visit.done
    svc.poke.assert_not_called()
    await svc.process_points(1, earned("WATCH_STREAK"))
    assert svc.visit.done
    svc.poke.assert_called_once()


@pytest.mark.asyncio
async def test_one_info_per_claim(caplog):
    # the successful claim logs the INFO line; the CLAIM points-earned only DEBUG
    svc, _, _ = setup()
    with caplog.at_level(logging.DEBUG, logger="TwitchDrops"):
        await svc.process_points(1, claim_msg())
        await svc.process_points(1, earned("WATCH"))
        await svc.process_points(1, earned("CLAIM", gain=50))
    infos = [r for r in caplog.records if r.levelno == logging.INFO]
    assert [r.getMessage() for r in infos] == ["Claimed channel points bonus on A"]
    assert any("50" in r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG)
    assert all("1510" not in r.getMessage() for r in caplog.records if r.levelno > logging.DEBUG)


@pytest.mark.asyncio
async def test_failed_claim_logs_no_info_and_is_retried(caplog):
    # a failed request must not mark the claim as done
    gql = AsyncMock(side_effect=[TimeoutError(), CLAIM_OK, CLAIM_OK])
    svc, tw, _ = setup(gql=gql)
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        await svc.process_points(1, claim_msg())
        assert not [r for r in caplog.records if r.levelno == logging.INFO]
        await svc.process_points(1, claim_msg())
        await svc.process_points(1, claim_msg())
    assert len(sent(tw)) == 2
    assert len([r for r in caplog.records if r.levelno == logging.INFO]) == 1


@pytest.mark.asyncio
async def test_claim_reply_with_error_field_is_not_marked(caplog):
    reply = {"data": {"claimCommunityPoints": {"error": {"code": "NOT_FOUND"}}}}
    svc, tw, _ = setup(gql=AsyncMock(return_value=reply))
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        await svc.process_points(1, claim_msg())
    assert "abc" not in svc._claimed
    assert not [r for r in caplog.records if r.levelno == logging.INFO]
    assert caplog.messages == ["Twitch request ClaimCommunityPoints was not accepted (NOT_FOUND)"]


@pytest.mark.asyncio
async def test_claim_reply_without_error_is_marked(caplog):
    svc, tw, _ = setup(gql=AsyncMock(return_value=CLAIM_OK))
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        await svc.process_points(1, claim_msg())
    assert "abc" in svc._claimed
    assert len([r for r in caplog.records if r.levelno == logging.INFO]) == 1


@pytest.mark.asyncio
async def test_claim_in_flight_is_sent_once():
    import asyncio

    release = asyncio.Event()

    async def slow(_op, **_):
        await release.wait()
        return {"data": {}}

    svc, tw, _ = setup(gql=AsyncMock(side_effect=slow))
    first = asyncio.create_task(svc.process_points(1, claim_msg()))
    await asyncio.sleep(0)
    second = asyncio.create_task(svc.process_points(1, claim_msg()))
    await asyncio.sleep(0)
    assert len(sent(tw)) == 1
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), 1)
    assert len(sent(tw)) == 1


@pytest.mark.asyncio
async def test_bool_balance_is_ignored():
    svc, _, _ = setup()
    await svc.process_points(1, earned("WATCH", balance=True))
    assert svc.balances == {}


@pytest.mark.asyncio
async def test_no_claim_on_a_channel_drops_can_use():
    # a mineable channel is not idle watched, even if the loop has not noticed yet
    svc, tw, _ = setup()
    tw.can_watch.return_value = True
    await svc.process_points(1, claim_msg())
    await svc.process_points(1, earned("WATCH"))
    assert sent(tw) == []
    tw.gui.status.update.assert_not_called()


@pytest.mark.asyncio
async def test_unexpected_points_error_is_logged_like_process_drops(caplog):
    # process_points runs as a websocket callback task; task_wrapper logs the traceback
    # (then re-raises into that task, exactly as for process_drops)
    svc, _, _ = setup()
    svc._points_earned = AsyncMock(side_effect=RuntimeError("boom"))
    with caplog.at_level(logging.ERROR, logger="TwitchDrops"), pytest.raises(RuntimeError):
        await svc.process_points(1, earned("WATCH"))
    assert [r.getMessage() for r in caplog.records] == ["Exception in process_points task"]


@pytest.mark.asyncio
async def test_points_message_is_not_logged(caplog):
    svc, _, _ = setup()
    with caplog.at_level(logging.DEBUG, logger="TwitchDrops"):
        await svc.process_points(1, earned("WATCH"))
    assert "points-earned" not in caplog.text and "1510" not in caplog.text


@pytest.mark.asyncio
async def test_refresh_points_reads_balance_and_claims_open_bonus():
    context = {"data": {"community": {"channel": {"self": {"communityPoints": {
        "balance": 900, "availableClaim": {"id": "x"},
    }}}}}}
    svc, tw, watched = setup(gql=AsyncMock(side_effect=[context, CLAIM_OK, context]))
    await svc.refresh_points(watched)
    assert svc.balances == {123: 900}
    ops = sent(tw)
    assert [o["operationName"] for o in ops] == ["ChannelPointsContext", "ClaimCommunityPoints"]
    assert ops[0]["variables"] == {"channelLogin": "a"}
    assert ops[1]["variables"]["input"]["claimID"] == "x"
    await svc.refresh_points(watched)
    assert [o["operationName"] for o in sent(tw)].count("ClaimCommunityPoints") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    {}, {"type": "points-earned"}, {"type": "points-earned", "data": []},
    {"type": "points-earned", "data": {"channel_id": "x"}},
    {"type": "points-earned", "data": {"channel_id": "123", "point_gain": 5, "balance": "n"}},
    {"type": "claim-available", "data": {"claim": {"id": 5, "channel_id": "123"}}},
    {"type": "claim-available", "data": {"claim": None}},
    {"type": "claim-available", "data": {"claim": {"id": "a", "channel_id": None}}},
    {"type": 5, "data": None},
])
async def test_malformed_points_message_is_ignored(message):
    svc, tw, _ = setup()
    await svc.process_points(1, message)
    assert sent(tw) == []
    assert svc.balances == {}


@pytest.mark.asyncio
async def test_gql_failures_log_one_warning_without_body(caplog):
    svc, tw, watched = setup(gql=AsyncMock(side_effect=TimeoutError("secret-body")))
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        await svc.process_points(1, claim_msg())
        await svc.refresh_points(watched)
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2
    assert "secret-body" not in caplog.text
    svc, tw, _ = setup(gql=AsyncMock(return_value={"errors": [{"message": "secret-body"}]}))
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        await svc.process_points(1, claim_msg("z"))
    assert len(caplog.records) == 1 and "secret-body" not in caplog.text


@pytest.mark.asyncio
async def test_numeric_channel_id_in_points_messages():
    # both message types normalise the channel id the same way
    svc, tw, _ = setup()
    svc.visit = Visit(123, 10, 0.0)
    await svc.process_points(1, earned("WATCH_STREAK", channel_id=123))
    assert svc.balances == {123: 1510}
    assert svc.visit.done
    await svc.process_points(1, claim_msg(channel_id=123))
    assert [o["operationName"] for o in sent(tw)] == ["ClaimCommunityPoints"]


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", [True, 12.3, "\u00b9\u00b2\u00b3", "-123", " 123"])
async def test_unusable_channel_id_is_ignored(channel_id):
    svc, tw, _ = setup()
    svc.visit = Visit(123, 10, 0.0)
    await svc.process_points(1, earned("WATCH_STREAK", channel_id=channel_id))
    await svc.process_points(1, claim_msg(channel_id=channel_id))
    assert svc.balances == {}
    assert not svc.visit.done
    assert sent(tw) == []


@pytest.mark.asyncio
async def test_empty_claim_id_is_not_sent():
    context = {"data": {"community": {"channel": {"self": {"communityPoints": {
        "balance": 900, "availableClaim": {"id": ""},
    }}}}}}
    svc, tw, watched = setup(gql=AsyncMock(return_value=context))
    await svc.process_points(1, claim_msg(claim_id=""))
    await svc.refresh_points(watched)
    assert [o["operationName"] for o in sent(tw)] == ["ChannelPointsContext"]


@pytest.mark.asyncio
async def test_points_context_timeout_uses_the_request_prefix(caplog, monkeypatch):
    # the 15 s limit is a literal: a wait_for that times out at once stands in for it
    async def timed_out(coro, timeout):
        coro.close()
        raise TimeoutError

    svc, tw, watched = setup()
    monkeypatch.setattr("src.services.idle_watch.asyncio.wait_for", timed_out)
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        await svc.refresh_points(watched)
    assert caplog.messages == ["Twitch request ChannelPointsContext timed out"]


@pytest.mark.asyncio
async def test_list_reply_to_a_single_claim_is_rejected(caplog):
    svc, tw, _ = setup(gql=AsyncMock(return_value=[CLAIM_OK]))
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        await svc.process_points(1, claim_msg())
    assert "abc" not in svc._claimed
    assert caplog.messages == ["Twitch request ClaimCommunityPoints returned errors"]


def context(claim_id="x"):
    claim = {"id": claim_id} if claim_id else None
    return {"data": {"community": {"channel": {"self": {"communityPoints": {
        "balance": 900, "availableClaim": claim,
    }}}}}}


def mined_campaign(game, *, earn=True):
    """An inventory campaign of game with a drop TDM can still earn, unless not earn."""
    return SimpleNamespace(game=game, can_earn=MagicMock(return_value=earn))


def mine(tw, *ids):
    """ids become campaigns of a game TDM mines with a drop left: a stream listing one stays out of the second slot."""
    game = SimpleNamespace(name="Mined", is_special=lambda: False)
    tw.wanted_games = [game]
    tw._campaigns = {i: mined_campaign(game) for i in ids}


def tick_setup(gql, *live):
    """A real _tick on a fake client: live channels in list order, track() a no-op."""
    live = live or (SimpleNamespace(id=123, name="A", login="a", online=True, banned=False, broadcast_id=77),)
    current = {"live": list(live), "watching": None}
    tw = SimpleNamespace(
        channels={c.id: c for c in live},
        settings=SimpleNamespace(**POINTS_OPTIONS, idle_channels=[c.login for c in live], claim_channel_points=True,
                                 share_watch_streaks=False),
        gql_request=gql,
        gui=SimpleNamespace(points=MagicMock(), status=MagicMock()),
        watching_channel=SimpleNamespace(get_with_default=lambda d: current["watching"] or d),
        can_watch=MagicMock(return_value=False),
        is_mining_time=MagicMock(return_value=True),
        logged_in_user_id=lambda: 1,
        stop_watching=MagicMock(),
        change_state=MagicMock(),
        watch=MagicMock(side_effect=lambda c, update_status=True: current.__setitem__("watching", c)),
        _campaigns={},
        wanted_games=[],
    )
    svc = IdleWatchService(tw)
    svc._task = MagicMock(done=lambda: False)
    svc.track = AsyncMock()
    svc.live_channels = lambda: current["live"]
    # these tests cover the watched channel's reads; the batched read of all channels has its own tests
    svc._reader = SimpleNamespace(read_new=AsyncMock(return_value=False), read_due=AsyncMock(), note_read=MagicMock())
    return svc, tw, current


def names(tw):
    return [o["operationName"] for o in sent(tw)]


@pytest.mark.asyncio
async def test_tick_hands_a_picked_channel_drops_can_use_to_drops_unwatched(caplog):
    # the pick can be mined: no watch, balance read or claim before CHANNEL_SWITCH takes it
    svc, tw, _ = tick_setup(AsyncMock(side_effect=[context(), CLAIM_OK]))
    tw.can_watch.return_value = True
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        assert await svc._tick() is True
    assert sent(tw) == []
    tw.watch.assert_not_called()
    tw.change_state.assert_called_once_with(State.CHANNEL_SWITCH)
    assert "Idle watching stopped: a drop channel can be watched" in caplog.messages


@pytest.mark.asyncio
async def test_claim_and_points_read_refuse_a_channel_drops_can_use():
    svc, tw, watched = setup(gql=AsyncMock(side_effect=[context(), CLAIM_OK]))
    tw.can_watch.return_value = True
    await svc.claim(watched, "x")
    await svc.refresh_points(watched)
    assert sent(tw) == []


@pytest.mark.asyncio
async def test_no_claim_while_paused_or_outside_mining_hours():
    # can_watch is False then too, so the drops check alone would let the claim through
    svc, tw, watched = setup(gql=AsyncMock(side_effect=[context(), CLAIM_OK]))
    tw.is_mining_time.return_value = False
    await svc.process_points(1, claim_msg())
    await svc.claim(watched, "x")
    await svc.refresh_points(watched)
    assert "ClaimCommunityPoints" not in names(tw)


FAILED_CLAIMS = [
    TimeoutError(),
    {"data": {"claimCommunityPoints": {"error": {"code": "INTERNAL"}}}},
    {"data": {"claimCommunityPoints": {}}},
    {"data": {"claimCommunityPoints": {"error": None}}},
    {"data": {"claimCommunityPoints": {"error": None, "claim": None}}},
    {"data": {"claimCommunityPoints": None}},
    # a claim object counts only with its id
    {"data": {"claimCommunityPoints": {"error": None, "claim": {}}}},
    {"data": {"claimCommunityPoints": {"error": None, "claim": {"id": ""}}}},
    {"data": {"claimCommunityPoints": {"error": None, "claim": {"id": 5}}}},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", FAILED_CLAIMS, ids=repr)
async def test_failed_claim_is_retried_on_the_next_tick_until_it_succeeds(failure):
    gql = AsyncMock(side_effect=[context(), failure, context(), CLAIM_OK])
    svc, tw, _ = tick_setup(gql)
    await svc._tick()
    assert names(tw) == ["ChannelPointsContext", "ClaimCommunityPoints"]
    assert "x" not in svc._claimed
    await svc._tick()
    await svc._tick()  # claimed: no further read
    assert names(tw) == ["ChannelPointsContext", "ClaimCommunityPoints"] * 2
    assert "x" in svc._claimed


@pytest.mark.asyncio
async def test_claim_retry_stops_when_the_bonus_is_gone():
    gql = AsyncMock(side_effect=[context(), FAILED_CLAIMS[1], context(None)])
    svc, tw, _ = tick_setup(gql)
    for _ in range(3):
        await svc._tick()
    assert names(tw) == ["ChannelPointsContext", "ClaimCommunityPoints", "ChannelPointsContext"]


@pytest.mark.asyncio
async def test_claim_retry_stops_on_a_channel_change():
    a = SimpleNamespace(id=123, name="A", login="a", online=True, banned=False, broadcast_id=77)
    b = SimpleNamespace(id=7, name="B", login="b", online=True, banned=False, broadcast_id=78)
    # b's points read fails, so only the channel change can end a's retry
    gql = AsyncMock(side_effect=[context(), FAILED_CLAIMS[1], TimeoutError()])
    svc, tw, current = tick_setup(gql, a, b)
    svc.visited = {77: 123, 78: 7}  # both visited: the pick is the first live channel
    await svc._tick()
    current["live"] = [b]  # a goes offline
    await svc._tick()
    await svc._tick()
    assert names(tw) == ["ChannelPointsContext", "ClaimCommunityPoints", "ChannelPointsContext"]
    assert sent(tw)[2]["variables"] == {"channelLogin": "b"}


@pytest.mark.asyncio
async def test_claim_retries_stop_after_two_per_channel():
    # a bonus Twitch keeps offering and refusing is read again twice, then left to claim-available
    svc, tw, _ = tick_setup(AsyncMock(side_effect=[context(), FAILED_CLAIMS[1]] * 3))
    for _ in range(5):
        await svc._tick()
    assert names(tw) == ["ChannelPointsContext", "ClaimCommunityPoints"] * 3


@pytest.mark.asyncio
async def test_a_successful_claim_resets_the_retry_count():
    replies = [
        context(), FAILED_CLAIMS[1],  # tick 1: the claim fails
        context(), CLAIM_OK,  # tick 2: first retry succeeds
        FAILED_CLAIMS[1],  # claim-available for a new bonus fails
        context("abc"), FAILED_CLAIMS[1],  # tick 3: retry 1 of the new bonus
        context("abc"), FAILED_CLAIMS[1],  # tick 4: retry 2
    ]
    svc, tw, _ = tick_setup(AsyncMock(side_effect=replies))
    await svc._tick()
    await svc._tick()
    await svc.process_points(1, claim_msg())
    for _ in range(3):
        await svc._tick()
    assert names(tw) == [
        "ChannelPointsContext", "ClaimCommunityPoints", "ChannelPointsContext", "ClaimCommunityPoints",
        "ClaimCommunityPoints",
        "ChannelPointsContext", "ClaimCommunityPoints", "ChannelPointsContext", "ClaimCommunityPoints",
    ]


@pytest.mark.asyncio
async def test_a_channel_change_resets_the_retry_count():
    a = SimpleNamespace(id=123, name="A", login="a", online=True, banned=False, broadcast_id=77)
    b = SimpleNamespace(id=7, name="B", login="b", online=True, banned=False, broadcast_id=78)
    svc, tw, current = tick_setup(AsyncMock(side_effect=[context(), FAILED_CLAIMS[1]] * 6), a, b)
    svc.visited = {77: 123, 78: 7}
    for _ in range(4):
        await svc._tick()  # a: one claim and two retries, then nothing
    current["live"] = [b]
    for _ in range(4):
        await svc._tick()  # b: the same again
    assert names(tw) == ["ChannelPointsContext", "ClaimCommunityPoints"] * 6
    assert [o["variables"] for o in sent(tw)[6::2]] == [{"channelLogin": "b"}] * 3


@pytest.mark.asyncio
async def test_a_leftover_channel_the_loop_did_not_pick_gets_no_claim_or_points():
    # idle entry: the drop channel watched before is still watching_channel until the loop's first pick
    leftover = SimpleNamespace(id=555, name="X", login="x", online=True, banned=False)
    svc, tw, _ = setup(watched=leftover)
    svc.watched = None
    await svc.process_points(1, claim_msg(channel_id="555"))
    await svc.process_points(1, earned("WATCH", channel_id="555", balance=777))
    assert sent(tw) == []
    assert svc.balances == {}
    tw.gui.status.update.assert_not_called()
    svc.watched = leftover  # even as the loop's pick, an unlisted channel gets no claim
    await svc.process_points(1, claim_msg(channel_id="555"))
    await svc.claim(leftover, "direct")
    assert sent(tw) == []
    tw.settings.idle_channels.append("x")  # once listed, it is idle watched
    await svc.process_points(1, claim_msg(channel_id="555"))
    assert [op["operationName"] for op in sent(tw)] == ["ClaimCommunityPoints"]


@pytest.mark.asyncio
async def test_a_re_watch_of_the_same_pick_counts_as_a_claim_retry():
    # whatever clears watching_channel, the failed claim is retried at most CLAIM_RETRIES times
    async def gql(op):
        return context() if op["operationName"] == "ChannelPointsContext" else FAILED_CLAIMS[1]
    svc, tw, current = tick_setup(AsyncMock(side_effect=gql))
    for _ in range(8):
        current["watching"] = None
        await svc._tick()
    claims = [op for op in sent(tw) if op["operationName"] == "ClaimCommunityPoints"]
    assert len(claims) == 1 + CLAIM_RETRIES
    assert current["watching"] is not None  # it is still watched again each tick


# --- the startup read of every listed balance ---


def listed(cid, login, *, online=True):
    """A listed channel for the startup read: side mode reads its drops flag and AvailableDrops (one campaign)."""
    return SimpleNamespace(id=cid, name=login.upper(), login=login, online=online, banned=False, broadcast_id=cid * 10,
                           drops_enabled=False, fetch_drop_campaigns=AsyncMock(return_value=[{"id": "camp"}]))


def reads_gql(*, claims=False):
    """Every ChannelPointsContext answers balance 900, with claim id "c<login>" when claims."""
    def answer(op):
        return context("c" + op["variables"]["channelLogin"] if claims else None)

    async def gql(op):
        if isinstance(op, list):
            return [answer(o) for o in op]
        return answer(op) if op["operationName"] == "ChannelPointsContext" else CLAIM_OK
    return AsyncMock(side_effect=gql)


def reads_setup(monkeypatch, *channels, gql=None, side=False):
    """tick_setup with the real PointsReader and the online channels live; clock[0] is idle_watch's monotonic time."""
    clock = [1000.0]
    monkeypatch.setattr(idle_mod, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    svc, tw, current = tick_setup(gql or reads_gql(), *channels)
    current["live"] = [c for c in channels if c.online]
    svc._reader = PointsReader(tw, svc)
    if side:
        svc.mode = "side"
    return svc, tw, current, clock


def batches(tw):
    return [[op["variables"]["channelLogin"] for op in c.args[0]] for c in tw.gql_request.call_args_list
            if isinstance(c.args[0], list)]


def claims(tw):
    return [op["variables"]["input"]["claimID"] for op in sent(tw)
            if not isinstance(op, list) and op["operationName"] == "ClaimCommunityPoints"]


@pytest.mark.asyncio
async def test_first_tick_reads_every_listed_balance_once(monkeypatch):
    # side mode without a candidate: no pick, so no refresh_points; a lists a campaign, b is offline, drops can use c
    a, b, c = listed(1, "a"), listed(2, "b", online=False), listed(3, "c")
    svc, tw, _, clock = reads_setup(monkeypatch, a, b, c, side=True)
    tw.can_watch = MagicMock(side_effect=lambda ch: ch is c)
    mine(tw, "camp")
    svc._side_drops[a.broadcast_id] = (("camp",), clock[0], ())
    await svc._tick()
    assert batches(tw) == [["a", "b", "c"]]
    assert svc.balances == {1: 900, 2: 900, 3: 900}
    clock[0] += 10
    await svc._tick()
    # a new run in the same process reads nothing again
    tw.logged_in_user_id = lambda: 1
    svc._loop = AsyncMock()
    await svc._run()
    clock[0] += 10
    await svc._tick()
    assert batches(tw) == [["a", "b", "c"]]
    # the periodic read goes on with the live channels drops cannot use
    clock[0] += POINTS_READ_SECONDS
    await svc._tick()
    assert batches(tw) == [["a", "b", "c"], ["a"]]


@pytest.mark.asyncio
async def test_startup_read_claims_only_where_claims_are_allowed(monkeypatch):
    # a is the pick (read by refresh_points), b live, c offline: every answer has an open bonus
    a, b, c = listed(1, "a"), listed(2, "b"), listed(3, "c", online=False)
    svc, tw, _, _ = reads_setup(monkeypatch, a, b, c, gql=reads_gql(claims=True))
    await svc._tick()
    assert batches(tw) == [["b", "c"]]
    assert claims(tw) == ["ca", "cb"]


@pytest.mark.asyncio
async def test_startup_read_replaces_the_first_periodic_read(monkeypatch):
    a, b, c = listed(1, "a"), listed(2, "b"), listed(3, "c")
    svc, tw, _, clock = reads_setup(monkeypatch, a, b, c)
    await svc._tick()
    assert batches(tw) == [["b", "c"]]
    clock[0] += 30
    await svc._tick()
    assert batches(tw) == [["b", "c"]]
    clock[0] += POINTS_READ_SECONDS - 30
    await svc._tick()
    assert batches(tw) == [["b", "c"]] * 2


@pytest.mark.asyncio
async def test_startup_read_failure_waits_then_retries(monkeypatch, caplog):
    a, b = listed(1, "a"), listed(2, "b")
    batch = [TimeoutError(), [context(None)]]

    async def gql(op):
        if isinstance(op, list):
            result = batch.pop(0)
            if isinstance(result, BaseException):
                raise result
            return result
        return context(None)
    svc, tw, _, clock = reads_setup(monkeypatch, a, b, gql=AsyncMock(side_effect=gql))
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        await svc._tick()
    # one warning and no periodic read in the same tick
    assert caplog.messages == ["Twitch request ChannelPointsContext failed (TimeoutError)"]
    assert batches(tw) == [["b"]]
    clock[0] += 30
    await svc._tick()
    assert batches(tw) == [["b"]]
    clock[0] += POINTS_READ_SECONDS - 30
    await svc._tick()
    assert batches(tw) == [["b"], ["b"]]
    assert svc.balances[2] == 900


@pytest.mark.asyncio
async def test_a_short_reply_waits_before_reading_the_rest(monkeypatch):
    a, b, c, d = listed(1, "a"), listed(2, "b"), listed(3, "c"), listed(4, "d")

    async def gql(op):
        return [context(None)] * 2 if isinstance(op, list) else context(None)
    svc, tw, _, clock = reads_setup(monkeypatch, a, b, c, d, gql=AsyncMock(side_effect=gql))
    await svc._tick()
    assert batches(tw) == [["b", "c", "d"]]
    clock[0] += 30
    await svc._tick()
    assert batches(tw) == [["b", "c", "d"]]
    clock[0] += POINTS_READ_SECONDS - 30
    await svc._tick()
    assert batches(tw) == [["b", "c", "d"], ["d"]]


@pytest.mark.asyncio
async def test_a_channel_added_later_does_not_postpone_the_periodic_read(monkeypatch):
    a, b, c = listed(1, "a"), listed(2, "b"), listed(3, "c")
    svc, tw, current, clock = reads_setup(monkeypatch, a, b)
    await svc._tick()
    clock[0] += 100
    tw.channels[c.id] = c
    tw.settings.idle_channels.append("c")
    current["live"].append(c)
    await svc._tick()
    assert batches(tw) == [["b"], ["c"]]
    clock[0] += POINTS_READ_SECONDS - 100
    await svc._tick()
    assert batches(tw) == [["b"], ["c"], ["b", "c"]]


@pytest.mark.asyncio
async def test_a_bonus_the_watched_channel_missed_is_claimed_by_a_later_periodic_read(monkeypatch):
    # the pick's own read finds no bonus; one opens while its claim-available is lost (a reload pause):
    # the next batch skips the freshly read pick, the one after reads and claims it
    a, b = listed(1, "a"), listed(2, "b")
    svc, tw, _, clock = reads_setup(monkeypatch, a, b)
    svc.pick = lambda live, now: a  # the slot stays on a, as across a reload's quiet re-track
    await svc._tick()
    assert batches(tw) == [["b"]]
    tw.gql_request.side_effect = reads_gql(claims=True).side_effect
    clock[0] += POINTS_READ_SECONDS
    await svc._tick()
    assert batches(tw) == [["b"], ["b"]]
    clock[0] += POINTS_READ_SECONDS
    await svc._tick()
    assert batches(tw) == [["b"], ["b"], ["b", "a"]]
    assert claims(tw) == ["cb", "ca"]


@pytest.mark.asyncio
async def test_a_lone_watched_channel_gets_its_missed_bonus_claimed_too(monkeypatch):
    # without another channel to read no batch is sent, yet the period still starts: the pick's own read keeps
    # it out of the first period only, and it is not read twice in one period
    a = listed(1, "a")
    svc, tw, _, clock = reads_setup(monkeypatch, a)
    await svc._tick()
    assert batches(tw) == []
    tw.gql_request.side_effect = reads_gql(claims=True).side_effect
    clock[0] += POINTS_READ_SECONDS - 1
    await svc._tick()
    assert batches(tw) == []
    clock[0] += 1
    await svc._tick()
    assert batches(tw) == [["a"]]
    assert claims(tw) == ["ca"]


@pytest.mark.asyncio
async def test_the_new_pick_is_read_once_and_claimed_once(monkeypatch):
    svc, tw, _, _ = reads_setup(monkeypatch, listed(1, "a"), gql=reads_gql(claims=True))
    await svc._tick()
    assert names(tw) == ["ChannelPointsContext", "ClaimCommunityPoints"]
    assert claims(tw) == ["ca"]


@pytest.mark.asyncio
async def test_a_none_answer_counts_as_read(monkeypatch):
    # an entry its own GQL error failed is answered: it is not resent
    b, c = listed(2, "b"), listed(3, "c")
    svc, tw, _, _ = reads_setup(monkeypatch, b, c)
    svc._send_split = AsyncMock(return_value=[context(None), None])
    assert await svc._reader.read_new([b, c], 0) is True
    assert svc._reader._read_ids == {2, 3}
    assert await svc._reader.read_new([b, c], 1) is False
    svc._send_split.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_channel_tracked_later_is_read_once(monkeypatch):
    a, b = listed(1, "a"), listed(2, "b", online=False)
    svc, tw, _, clock = reads_setup(monkeypatch, a, b)
    del tw.channels[b.id]  # listed, not tracked yet
    await svc._tick()
    assert batches(tw) == []
    tw.channels[b.id] = b
    clock[0] += 30
    await svc._tick()
    clock[0] += 30
    await svc._tick()
    assert batches(tw) == [["b"]]


@pytest.mark.asyncio
async def test_account_change_reads_again(monkeypatch):
    a, b = listed(1, "a"), listed(2, "b", online=False)
    svc, tw, _, clock = reads_setup(monkeypatch, a, b)
    await svc._tick()
    svc.reset()
    clock[0] += 30
    await svc._tick()
    assert batches(tw) == [["b"], ["a", "b"]]


@pytest.mark.asyncio
async def test_side_mode_periodic_read_includes_non_candidates(monkeypatch):
    a = listed(1, "a")
    svc, tw, _, clock = reads_setup(monkeypatch, a, side=True)
    mine(tw, "camp")
    svc._side_drops[a.broadcast_id] = (("camp",), clock[0], ())
    await svc._tick()
    clock[0] += POINTS_READ_SECONDS
    await svc._tick()
    assert batches(tw) == [["a"], ["a"]]
