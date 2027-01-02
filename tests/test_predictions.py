"""Offline prediction coverage with real idle callbacks, a temp ledger and a synthetic clock."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from src.config import GQL_OPERATIONS, MAX_CHANNELS, WebsocketTopic
from src.config.settings import Settings
from src.services.idle_events import IdleEvents
from src.services.idle_ledger import IdleLedger
from src.services.predictions import Prediction
from tests.test_idle_raids import miner as miner
from tests.test_idle_watch import ban_reply
from tests.test_prediction_settings import policy


NOW = 1_800_000_000.0
ACCOUNT = "predictions-user-v1.42"
CHANNEL = "predictions-channel-v1.1"


def event(event_id="e1", *, kind="event-created", opened=NOW - 54, **changes):
    return {"type": kind, "data": {"event": {
        "id": event_id, "channel_id": "1", "status": "ACTIVE",
        "created_at": datetime.fromtimestamp(opened, UTC).isoformat(), "prediction_window_seconds": 60,
        "outcomes": [
            {"id": "left", "total_users": 20, "total_points": 40},
            {"id": "right", "total_users": 10, "total_points": 70},
        ],
        **changes,
    }}}


def balance(points=1_999, channel_id="1"):
    return {"data": {"community": {"channel": {
        "id": channel_id, "self": {"communityPoints": {"balance": points}},
    }}}}


def manual():
    return {"type": "prediction-made", "data": {"prediction": {"event_id": "e1"}}}


async def subscribe(tw, *, error=""):
    tw.now = NOW - 60
    await tw.events.follow(tw.current)
    ws = tw.websocket.websockets[0]
    tw.socket = ws
    ws._ws.set(SimpleNamespace(closed=False, send_json=AsyncMock(), close=AsyncMock()))
    assert set(ws.topics) == {ACCOUNT, CHANNEL}
    await ws.send({"type": "LISTEN", "data": {"topics": list(ws.topics)}})
    nonce = ws._ws.get_with_default(None).send_json.await_args.args[0]["nonce"]
    assert ws.listening_since(ACCOUNT) is None

    async def receive(messages, timeout):
        messages.append({"type": "RESPONSE", "nonce": nonce, "error": error})

    ws._gather_recv = receive
    await ws._handle_recv()
    tw.now = NOW


@pytest_asyncio.fixture
async def watch(miner, monkeypatch, tmp_path):
    tw = miner
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr("src.services.predictions.time", lambda: tw.now)
    monkeypatch.setattr("src.websocket.websocket.time", lambda: tw.now)
    tw.settings = Settings()
    tw.settings.idle_channels = ["one"]
    tw.settings.predictions = policy(percent=5)
    tw.bets = []
    tw.balance = balance()
    tw.barrier = None

    async def dispatch(op):
        assert op.single_attempt and op.dispatch_allowed()
        if op["operationName"] == "ChannelPointsContext":
            assert op["variables"] == {"channelLogin": "one"}
            return tw.balance
        assert op["operationName"] == "MakePrediction"
        if tw.barrier:
            await tw.barrier()
        if op.dispatch_allowed():
            tw.bets.append(op["variables"]["input"])
            raise TimeoutError("private transaction")
        return None

    tw.gql_request.side_effect = dispatch
    await subscribe(tw)
    return tw


@pytest.mark.asyncio
@pytest.mark.parametrize(("strategy", "percent", "maximum", "amount", "winner"), [
    ("most_voted", 5, 100, 99, "left"), ("most_points", 75, 100, 100, "right"),
    ("most_points", 100, 250_000, 1_999, "right"), ("most_voted", 1, 10, 10, "left"),
])
async def test_single_attempt_including_after_a_lost_response_and_restart(
    watch, strategy, percent, maximum, amount, winner, caplog,
):
    tw = watch
    tw.settings.predictions = policy(strategy=strategy, percent=percent, maximum=maximum)
    topic = tw.socket.topics[CHANNEL]
    await asyncio.gather(topic(event()), topic(event()), topic(event(kind="event-updated")))
    [bet] = tw.bets
    assert bet["points"] == amount and bet["eventID"] == "e1" and bet["outcomeID"] == winner
    assert len(bet["transactionID"]) == 32 and bet["transactionID"] not in caplog.text
    assert "private transaction" not in caplog.text
    assert not GQL_OPERATIONS["MakePrediction"].single_attempt
    path = tw.events.ledger.path
    await tw.events.follow(None)
    tw.events = IdleEvents(tw, tw.idle)
    tw.events.ledger = IdleLedger(path)
    await subscribe(tw)
    await tw.socket.topics[CHANNEL](event())
    assert len(tw.bets) == 1
    assert tw.gql_request.await_count == 3  # two balance reads but only one mutation


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    None, {}, balance(True), balance("500"), balance(-1), balance(199), balance(2000, "2"),
    {"errors": [{}], **balance()}, {"data": {"community": {"channel": None}}},
])
async def test_missing_malformed_or_insufficient_balance_never_spends(watch, reply):
    watch.balance = reply
    await watch.socket.topics[CHANNEL](event())
    assert watch.gql_request.await_count == 1 and not watch.bets
    assert not watch.events.ledger.path.exists()


@pytest.mark.parametrize("changes", [
    {"prediction_window_seconds": True}, {"prediction_window_seconds": -10},
    {"prediction_window_seconds": 1801}, {"created_at": "yesterday"},
    {"created_at": "2027-01-01T00:00:00"}, {"outcomes": None}, {"outcomes": [{"id": "x"}]},
    {"outcomes": [{"id": "a", "total_users": True}, {"id": "b", "total_users": 3}]},
    {"outcomes": [{"id": "a", "total_users": 0}, {"id": "a", "total_users": 3}]},
    {"outcomes": [{"id": "a", "total_users": -5}, {"id": "b", "total_users": 3}]},
])
def test_invalid_event_data(changes):
    assert Prediction.parse(event(**changes)["data"]["event"], "total_users") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("incoming", [
    event(kind="event-updated"), event(status="LOCKED"), event(opened=NOW + 1),
    event(opened=NOW - 59), event(opened=NOW - 61), event(event_id="bad id"),
    event(channel_id="2"), {}, {"type": "event-created", "data": None},
])
async def test_ignore_unobserved_or_closed_events(watch, incoming):
    await watch.socket.topics[CHANNEL](incoming)
    assert not watch.bets
    watch.gql_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_tied_outcomes_or_unwritable_ledger_skip(watch):
    tied = event()
    tied["data"]["event"]["outcomes"][0]["total_users"] = 10
    await watch.socket.topics[CHANNEL](tied)
    assert not watch.events.ledger.path.exists() and not watch.bets
    watch.events.ledger.path.write_bytes(b"corrupt")
    watch.now += 60
    await watch.socket.topics[CHANNEL](event("second", opened=watch.now - 55))
    assert not watch.bets
    assert watch.events.ledger.path.read_bytes() == b"corrupt"


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", [
    "disconnect", "new_subscription", "account", "signout", "switch", "broadcast", "ban", "drops",
    "pause", "limit", "off", "close", "manual", "late", "winner",
])
async def test_recheck_right_before_mutation_dispatch(watch, cause):
    tw = watch

    async def change():
        if cause == "disconnect":
            tw.socket.request_reconnect()
        elif cause == "new_subscription":
            tw.socket._listens[ACCOUNT] = NOW
        elif cause == "account":
            tw._auth_state.user_id = 43
        elif cause == "signout":
            tw._auth_state.logged_in = False
        elif cause == "switch":
            tw.idle.channel = None
        elif cause == "broadcast":
            tw.current._stream.broadcast_id += 1
        elif cause == "ban":
            tw.current.update_ban_status(ban_reply({"isPermanent": True}))
        elif cause == "drops":
            tw.watching_channel.set(tw.current)
        elif cause == "pause":
            tw.mining_time = False
        elif cause == "limit":
            tw.settings.predictions["maximum"] = 50
        elif cause == "off":
            tw.settings.predictions["enabled"] = False
        elif cause == "close":
            await tw.events.predictions.process_event(1, event(kind="event-updated", status="LOCKED"))
        elif cause == "manual":
            await tw.events.predictions.process_account(42, manual())
        elif cause == "late":
            tw.now += 5
        elif cause == "winner":
            changed = event(kind="event-updated")
            changed["data"]["event"]["outcomes"][0]["total_users"] = 0
            await tw.events.predictions.process_event(1, changed)

    tw.barrier = change
    await tw.socket.topics[CHANNEL](event())
    assert not tw.bets and tw.gql_request.await_count == 2


@pytest.mark.asyncio
async def test_rejected_subscriptions_and_earlier_manual_participation(watch):
    tw = watch
    await tw.events.follow(None)
    await subscribe(tw, error="ERR_BADAUTH")
    await tw.socket.topics[CHANNEL](event())
    assert tw.socket.listening_since(ACCOUNT) is None
    await tw.events.follow(None)
    await subscribe(tw)
    assert tw.socket.listening_since(ACCOUNT) == NOW - 60
    await tw.socket.topics[ACCOUNT](manual())
    await tw.socket.topics[CHANNEL](event())
    tw.gql_request.assert_not_called()


@pytest.mark.asyncio
async def test_drain_long_timer_on_capacity_eviction_without_losing_drop_topics(watch):
    tw = watch
    payload = event(opened=NOW - 2)
    tw.socket._handle_message({"data": {"topic": CHANNEL, "message": json.dumps(payload)}})
    await asyncio.sleep(0)
    assert tw.events.predictions._pending
    assert MAX_CHANNELS == 199
    required = [WebsocketTopic("User", name, 42, AsyncMock()) for name in ("Drops", "Notifications")]
    required += [
        WebsocketTopic("Channel", name, i, AsyncMock()) for i in range(MAX_CHANNELS)
        for name in ("StreamUpdate", "StreamState")
    ]
    tw.websocket.add_topics(required)
    await tw.events.follow(tw.current)
    assert not tw.events.predictions._pending and not tw.events._tasks
    assert {name for ws in tw.websocket.websockets for name in ws.topics} == set(map(str, required))
    tw.gql_request.assert_not_called()


@pytest.mark.asyncio
async def test_no_consent_on_different_account(watch):
    watch._auth_state.user_id = 43
    await watch.events.follow(watch.current)
    assert not any(ws.topics for ws in watch.websocket.websockets)
    watch.gql_request.assert_not_called()
