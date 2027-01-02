"""Offline prediction coverage with real idle callbacks, a temp ledger and a synthetic clock."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import pytest_asyncio

from src.api.gql_client import GQLClient
from src.api.http_client import HTTPClient
from src.auth.session_bundle import SessionError
from src.config import GQL_OPERATIONS, MAX_CHANNELS, ClientType, State, WebsocketTopic
from src.config.settings import Settings
from src.services.idle_events import IdleEvents
from src.services.idle_ledger import IdleLedger
from src.services.predictions import Prediction
from tests.test_idle_raids import unconfirmed as unconfirmed
from tests.test_idle_watch import ban_reply
from tests.test_imported_session import bundle_data, imported, login, transport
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


async def acknowledge(ws, *, error=""):
    if not ws._ws.has_value():
        ws._ws.set(SimpleNamespace(closed=False, send_json=AsyncMock(), close=AsyncMock()))
    await ws._handle_topics()
    request = ws._ws.get_with_default(None).send_json.await_args.args[0]
    assert request["type"] == "LISTEN"
    assert all(ws.listening_since(name) is None for name in request["data"]["topics"])
    nonce = request["nonce"]

    async def receive(messages, timeout):
        messages.append({"type": "RESPONSE", "nonce": nonce, "error": error})

    ws._gather_recv = receive
    await ws._handle_recv()


async def subscribe(tw, *, error=""):
    tw.now = NOW - 60
    await tw.events.follow(tw.current)
    tw.socket = tw.websocket.websockets[0]
    assert set(tw.socket.topics) == {ACCOUNT, CHANNEL}
    tw.get_auth = AsyncMock(return_value=SimpleNamespace(access_token="synthetic"))
    assert tw.socket.listening_since(ACCOUNT) is None
    await acknowledge(tw.socket, error=error)
    tw.now = NOW


@pytest_asyncio.fixture
async def watch(unconfirmed, monkeypatch, tmp_path):
    tw = unconfirmed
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
    "pause", "manual_pick", "limit", "off", "close", "manual", "late", "winner", "same_timestamp",
])
async def test_recheck_right_before_mutation_dispatch(watch, cause):
    tw = watch

    async def change():
        if cause == "disconnect":
            tw.socket.request_reconnect()
        elif cause == "new_subscription":
            tw.socket._listens[ACCOUNT] = (NOW, "new")
        elif cause == "same_timestamp":
            tw.socket._listens[ACCOUNT] = (NOW - 60, "new")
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
        elif cause == "manual_pick":
            tw._manual_target_channel = tw.current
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


@pytest.mark.asyncio
@pytest.mark.parametrize("browser", [False, True])
@pytest.mark.parametrize("cause", ["unknown", "user_changed", "window_closed", "manual_bet"])
async def test_both_transports_recheck_actual_mutation_or_send_only_once(watch, browser, cause, tmp_path):
    tw = watch
    tw._state = State.IDLE
    auth = tw._auth_state
    auth._twitch = tw
    auth.headers = MagicMock(return_value={})
    auth.validate = AsyncMock(return_value=auth)
    auth.browser_active = browser
    http = HTTPClient(tw.settings, tw.gui, tw, ClientType.WEB)
    gql = GQLClient(http, auth, ClientType.WEB)

    async def request(op):
        if op["operationName"] == "ChannelPointsContext":
            return balance()
        return await gql.request(op)

    async def before_dispatch(*args):
        if cause == "user_changed":
            tw._auth_state.user_id = 43
        if cause == "window_closed":
            tw.now += 10
        if cause == "manual_bet":
            await tw.socket.topics[ACCOUNT](manual())
        return SimpleNamespace(timeout=SimpleNamespace(total=10), request=send)

    tw.gql_request = request
    if browser:
        client = transport()
        tw._browser = imported(tmp_path, [1000], client)
        await tw._browser.install(bundle_data())
        await tw._browser.authenticate(login())
        tw._browser.authenticate = before_dispatch
        client.request = send = AsyncMock(side_effect=SessionError("AUTH"))
    else:
        http.get_session = before_dispatch
        send = AsyncMock(side_effect=TimeoutError())
    await tw.socket.topics[CHANNEL](event())
    await tw.socket.topics[CHANNEL](event())
    if cause == "unknown":
        send.assert_awaited_once()
        assert send.await_args.kwargs["body" if browser else "json"]["operationName"] == "MakePrediction"
        if not browser:
            assert send.await_args.kwargs["allow_redirects"] is False
    else:
        send.assert_not_called()


@pytest.mark.asyncio
async def test_pair_never_takes_lone_raid_slot(watch):
    tw = watch
    await tw.events.follow(None)
    tw.settings.join_raids = True
    required = [
        WebsocketTopic("Channel", name, i, AsyncMock()) for i in range(MAX_CHANNELS)
        for name in ("StreamUpdate", "StreamState")
    ]
    tw.websocket.add_topics(required)
    await tw.events.follow(tw.current)
    assert [str(t) for t in tw.events._topics] == ["raid.1"]
    tw.websocket.remove_topics([str(required[-1])])
    await tw.events.follow(tw.current)
    assert set(map(str, tw.events._topics)) == {"raid.1", ACCOUNT, CHANNEL}


@pytest.mark.asyncio
async def test_timer_uses_last_valid_votes_and_fresh_balance(watch, monkeypatch):
    tw = watch
    # Pause at the timer boundary so an updated tally and balance arrive first.
    async def advance_clock(coro, timeout):
        assert timeout == 52
        updated = event(kind="event-updated", opened=NOW - 2)
        updated["data"]["event"]["outcomes"][1]["total_users"] = 50
        await tw.socket.topics[CHANNEL](updated)
        tw.balance = balance(800)
        tw.now += 52
        return await asyncio.wait_for(coro, timeout=0)

    monkeypatch.setattr(
        "src.services.predictions.asyncio", SimpleNamespace(wait_for=advance_clock, current_task=asyncio.current_task)
    )
    await tw.socket.topics[CHANNEL](event(opened=NOW - 2))
    [bet] = tw.bets
    assert bet["outcomeID"] == "right" and bet["points"] == 40


@pytest.mark.asyncio
async def test_do_not_buffer_received_manual_participation_until_a_quiet_period(watch, caplog):
    ws = watch.socket
    frame = SimpleNamespace(
        type=aiohttp.WSMsgType.TEXT,
        data=json.dumps({"type": "MESSAGE", "data": {"topic": ACCOUNT, "message": json.dumps(manual())}}),
    )
    transport = ws._ws.get_with_default(None)
    transport.receive = AsyncMock(side_effect=[frame, AssertionError("waiting for another frame")])
    messages = []
    with caplog.at_level("DEBUG", logger="TwitchDrops.websocket"):
        await type(ws)._gather_recv(ws, messages)
    assert messages == [json.loads(frame.data)] and "prediction-made" not in caplog.text
    transport.receive.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("topic", [ACCOUNT, CHANNEL])
async def test_received_but_not_dispatched_terminal_callback_blocks_queued_mutation(watch, topic):
    tw = watch
    ws = tw.socket
    message = manual() if topic == ACCOUNT else event(kind="event-updated", status="LOCKED")

    async def receive(messages, timeout):
        messages.append({"type": "MESSAGE", "data": {"topic": topic, "message": json.dumps(message)}})

    async def race():
        ws._gather_recv = receive
        receiver = asyncio.create_task(ws._handle_recv())
        await asyncio.sleep(0)
        assert receiver.done() and not receiver.exception()
        assert any(name == topic and not task.done() for task, name in ws._callback_tasks.items())

    tw.barrier = race
    await ws.topics[CHANNEL](event())
    assert tw.gql_request.await_count == 2 and not tw.bets


@pytest.mark.asyncio
async def test_real_websocket_callback_can_submit_its_own_decision(watch):
    ws = watch.socket
    ws._handle_message({"data": {"topic": CHANNEL, "message": json.dumps(event())}})
    await asyncio.gather(*ws._callback_tasks)
    assert len(watch.bets) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("late_message", [
    event(), event(kind="event-updated", updated_at=datetime.fromtimestamp(NOW - 10, UTC).isoformat()),
])
async def test_replayed_creation_or_old_tally_cannot_overwrite_newer_votes(watch, late_message):
    tw = watch
    dispatch = tw.gql_request.side_effect

    async def receive_update(op):
        if op["operationName"] == "ChannelPointsContext":
            latest = event(kind="event-updated", updated_at=datetime.fromtimestamp(NOW - 1, UTC).isoformat())
            latest["data"]["event"]["outcomes"][1]["total_users"] = 50
            await tw.socket.topics[CHANNEL](latest)
            await tw.socket.topics[CHANNEL](late_message)
        return await dispatch(op)

    tw.gql_request.side_effect = receive_update
    await tw.socket.topics[CHANNEL](event())
    [bet] = tw.bets
    assert bet["outcomeID"] == "right"


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["{", "{}", '["unexpected"]', '{"type":"prediction-made","data":null}'])
async def test_interrupted_participation_tracking_cancels_pending_event(watch, raw):
    ws = watch.socket
    pending = event(opened=NOW - 2)
    ws._handle_message({"data": {"topic": CHANNEL, "message": json.dumps(pending)}})
    await asyncio.sleep(0)
    assert watch.events.predictions._pending is not None
    ws._handle_message({"data": {"topic": ACCOUNT, "message": raw}})
    await asyncio.wait_for(asyncio.gather(*ws._callback_tasks, return_exceptions=True), timeout=5)
    assert watch.events.predictions._pending is None
    watch.gql_request.assert_not_called()


@pytest.mark.asyncio
async def test_same_channel_reenable_needs_new_listener_confirmation(watch):
    tw = watch
    ws = tw.socket
    tw.websocket.add_topics([WebsocketTopic("User", "Drops", 42, AsyncMock())])
    old = ws.topics[ACCOUNT]
    transport = ws._ws.get_with_default(None)
    first = transport.send_json.await_args.args[0]["nonce"]
    # Re-enable before the next subscription tick. The topic names are unchanged
    # and an unrelated Drops listener keeps the same socket alive.
    await tw.events.follow(None)
    await tw.events.follow(tw.current)
    assert ws.topics[ACCOUNT] is not old
    await ws._handle_topics()
    assert ws.listening_since(ACCOUNT) is None
    assert ws.listening_since(CHANNEL) is None
    requests = [call.args[0] for call in transport.send_json.await_args_list]
    latest = next(
        item for item in reversed(requests)
        if item["type"] == "LISTEN" and ACCOUNT in item["data"]["topics"]
    )
    assert latest["nonce"] != first
    assert set(latest["data"]["topics"]) == {ACCOUNT, CHANNEL}
    tw.now += 60
    await ws._handle_recv()  # delayed confirmation of the old subscription
    await ws.topics[CHANNEL](event(opened=tw.now - 54))
    tw.gql_request.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("ack_time", [60, 6, 5.5, 0])
async def test_moving_one_of_two_subscriptions_cannot_revive_a_pending_prediction(watch, ack_time):
    tw = watch
    await tw.events.follow(None)
    required = [WebsocketTopic("Channel", "StreamState", i, AsyncMock()) for i in range(49)]
    tw.websocket.add_topics(required)
    await tw.events.follow(tw.current)
    first, second = tw.websocket.websockets
    for ws in (first, second):
        assert len({ACCOUNT, CHANNEL}.intersection(ws.topics)) == 1
        await acknowledge(ws)
    tw.now += 60

    async def move_listener():
        # A host clock correction can put the new confirmation before event creation,
        # or at the exact same wall-clock time as the original confirmation.
        tw.now = NOW + ack_time
        tw.websocket.remove_topics([str(required[0])])
        await acknowledge(first)
        tw.now = NOW + 60

    tw.barrier = move_listener
    topic = next(ws.topics[CHANNEL] for ws in (first, second) if CHANNEL in ws.topics)
    await topic(event(opened=tw.now - 54))
    assert tw.websocket.websockets == [first]
    assert sorted(first.listening_since(name) for name in (ACCOUNT, CHANNEL)) == [NOW, NOW + ack_time]
    assert tw.gql_request.await_count == 2 and not tw.bets
