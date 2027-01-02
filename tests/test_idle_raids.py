"""The only account mutation here is sent to a synthetic GraphQL transport."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import pytest_asyncio

from src.api.gql_client import GQLClient
from src.api.http_client import HTTPClient
from src.auth.session_bundle import SessionError
from src.config import (
    GQL_OPERATIONS,
    MAX_CHANNELS,
    WS_TOPICS_LIMIT,
    ClientType,
    State,
    WebsocketTopic,
)
from src.config.settings import Settings
from src.core.client import Twitch
from src.exceptions import WebsocketClosed
from src.services.idle_events import IdleEvents
from src.services.idle_ledger import IdleLedger
from src.services.idle_watch import IdleChannel
from src.web import app as web_app
from src.web.app import SettingsUpdate
from src.web.managers.settings import SettingsManager
from src.websocket.pool import WebsocketPool
from src.websocket.websocket import Websocket
from tests.javascript_helpers import NODE
from tests.test_idle_watch import Miner, ban_reply, user
from tests.test_imported_session import bundle_data, imported, login, transport
from tests.test_priority_fallback_frontend import PRIORITY_SETUP
from tests.test_telegram_frontend import run_javascript


def raid(raid_id="sample-raid"):
    return {"type": "raid_update_v2", "raid": {
        "id": raid_id, "source_id": "1", "target_login": "untouched",
    }}


def topic(miner):
    return next(
        (ws.topics["raid.1"] for ws in miner.websocket.websockets if "raid.1" in ws.topics),
        None,
    )


@pytest_asyncio.fixture
async def unconfirmed(monkeypatch, tmp_path):
    tw = Miner(monkeypatch, ["one", "two"])
    tw._auth_state = SimpleNamespace(logged_in=True, user_id=42)
    tw._changing_auth = False
    tw._manual_target_channel = None
    tw.settings.join_raids = True
    tw.websocket = WebsocketPool(tw)
    monkeypatch.setattr(Websocket, "start_nowait", lambda ws: None)
    monkeypatch.setattr(Websocket, "connected", property(lambda ws: not ws._closed.is_set()))
    await tw.websocket.start()
    tw.gql_request = AsyncMock(return_value={"data": {"joinRaid": {"error": None}}})
    tw.current = IdleChannel(tw, id="1", login="one", display_name="One")
    tw.current.external_update(user(1)["data"]["user"], [])
    tw.idle.channel = tw.current
    tw.events = tw.idle._events
    tw.events.ledger = IdleLedger(tmp_path / "idle-actions.sqlite3")
    try:
        yield tw
    finally:
        await tw.events.follow(None)
        await tw.websocket.stop(clear_topics=True)


@pytest.fixture
def miner(unconfirmed, monkeypatch):
    """Ordinary callback tests assume the topic has already been acknowledged."""
    monkeypatch.setattr(
        Websocket, "subscription", lambda ws, name: (1.0, "sample") if name in ws.topics and ws.connected else None,
    )
    return unconfirmed


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["broadcast", "re-enable", "rejection", "timeout"])
async def test_only_current_successful_listen_acknowledgment_allows_a_raid(unconfirmed, boundary, monkeypatch):
    tw = unconfirmed
    clock = [100.0]
    monkeypatch.setattr("src.websocket.websocket.monotonic", lambda: clock[0])
    tw.get_auth = AsyncMock(return_value=SimpleNamespace(access_token="sample"))
    tw.websocket.add_topics([WebsocketTopic("User", "Drops", 42, AsyncMock())])
    await tw.events.follow(tw.current)
    ws = tw.websocket.websockets[0]
    socket = SimpleNamespace(closed=False, send_json=AsyncMock(), close=AsyncMock())
    ws._ws.set(socket)

    async def receive(frame):
        async def gather(messages, timeout):
            messages.append(frame)
        ws._gather_recv = gather
        await ws._handle_recv()
        await asyncio.gather(*ws._callback_tasks)

    async def ack(nonce, error=""):
        await receive({"type": "RESPONSE", "nonce": nonce, "error": error})

    def raid_frames():
        return [call.args[0] for call in socket.send_json.await_args_list if "raid.1" in call.args[0]["data"]["topics"]]

    update = {"type": "MESSAGE", "data": {"topic": "raid.1", "message": json.dumps(raid())}}
    await ws._handle_topics()
    original = raid_frames()[0]["nonce"]
    if boundary in ("broadcast", "re-enable"):
        await ack(original)
        assert tw.events.may_act(tw.current, "join_raids")
        if boundary == "broadcast":
            tw.current.external_update(user(1, broadcast=11)["data"]["user"], [])
        else:
            await tw.events.follow(None)
        await tw.events.follow(tw.current)
    else:
        if boundary == "rejection":
            await ack(original, "ERR_BADAUTH")
        await ws._handle_topics()
        assert len(raid_frames()) == 1
        clock[0] += 31
    await ws._handle_topics()
    await ack(original)
    await receive(update)
    tw.gql_request.assert_not_called()
    assert not tw.events.may_act(tw.current, "join_raids")
    assert [frame["type"] for frame in raid_frames()] == ["LISTEN", "UNLISTEN", "LISTEN"]
    assert len(socket.send_json.await_args_list) == 4  # One uninterrupted Drops subscription.
    await ack(raid_frames()[-1]["nonce"])
    await receive(update)
    tw.gql_request.assert_awaited_once()


@pytest.mark.asyncio
async def test_moving_a_topic_cannot_revive_a_join_authorized_on_the_retiring_socket(unconfirmed, monkeypatch):
    tw = unconfirmed
    # Both acknowledgments can have the same wall-clock time.
    monkeypatch.setattr("src.websocket.websocket.time", lambda: 200.0)
    tw.get_auth = AsyncMock(return_value=SimpleNamespace(access_token="sample"))
    core = [WebsocketTopic("Channel", "StreamState", i, AsyncMock()) for i in range(WS_TOPICS_LIMIT)]
    tw.websocket.add_topics(core)
    await tw.events.follow(tw.current)
    current, retiring = tw.websocket.websockets
    entered, release = asyncio.Event(), asyncio.Event()

    async def confirm(ws):
        await ws._handle_topics()
        nonce = ws._listens["raid.1"]
        assert isinstance(nonce, str)

        async def gather(messages, timeout):
            messages.append({"type": "RESPONSE", "nonce": nonce, "error": ""})

        ws._gather_recv = gather
        await ws._handle_recv()
        assert ws.listening_since("raid.1") == 200.0

    async def pending(op):
        entered.set()
        await release.wait()

    current._ws.set(SimpleNamespace(closed=False, send_json=AsyncMock(), close=AsyncMock()))
    retiring._ws.set(SimpleNamespace(closed=False, send_json=AsyncMock(), close=release.wait))
    tw.gql_request.side_effect = pending
    await current._handle_topics()
    await confirm(retiring)
    try:
        retiring._handle_message({"data": {"topic": "raid.1", "message": json.dumps(raid())}})
        await asyncio.wait_for(entered.wait(), timeout=5)
        allowed = tw.gql_request.await_args.args[0].dispatch_allowed
        assert allowed()
        tw.websocket.remove_topics([str(core[0])])
        assert tw.websocket.websockets == [current]
        assert not allowed()
        await confirm(current)
        assert not allowed()
        assert set(current.topics) == {"raid.1", *map(str, core[1:])}
    finally:
        release.set()
    await topic(tw)(raid("fresh"))
    assert tw.gql_request.await_count == 2


@pytest.mark.asyncio
async def test_reconnect_same_socket_and_clock_cannot_authorize_an_old_raid(unconfirmed, monkeypatch):
    tw = unconfirmed
    monkeypatch.setattr("src.websocket.websocket.time", lambda: 200.0)
    tw.get_auth = AsyncMock(return_value=SimpleNamespace(access_token="sample"))
    tw.wait_until_login = AsyncMock()
    tw.websocket.add_topics([WebsocketTopic("User", "Drops", 42, AsyncMock())])
    await tw.events.follow(tw.current)
    ws = tw.websocket.websockets[0]
    entered, cancelled, release, finished = (asyncio.Event() for _ in range(4))
    nonces, checks = [], []
    steps = iter(("ack", "raid", "reconnect", "ack", "close"))

    async def delayed_transport(op):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            # A delayed transport may still reach the final send check after cancellation.
            cancelled.set()
            await release.wait()
        checks.append(op.dispatch_allowed())
        finished.set()

    async def connect(*args, **kwargs):
        yield SimpleNamespace(closed=False, send_json=AsyncMock(), close_code=1000)
        await cancelled.wait()
        checks.append(tw.gql_request.await_args.args[0].dispatch_allowed())
        yield SimpleNamespace(closed=False, send_json=AsyncMock(), close_code=1000)

    async def gather(messages, timeout):
        step = next(steps)
        if step == "ack":
            nonce = ws._listens["raid.1"]
            nonces.append(nonce)
            messages.append({"type": "RESPONSE", "nonce": nonce, "error": ""})
        elif step == "raid":
            messages.append({"type": "MESSAGE", "data": {"topic": "raid.1", "message": json.dumps(raid())}})
        elif step == "reconnect":
            await entered.wait()
            checks.append(tw.gql_request.await_args.args[0].dispatch_allowed())
            messages.append({"type": "RECONNECT"})
        else:
            release.set()
            await finished.wait()
            raise WebsocketClosed(received=True)

    tw.gql_request.side_effect = delayed_transport
    ws._backoff_connect = connect
    ws._handle_ping = AsyncMock()
    ws._gather_recv = gather
    try:
        await asyncio.wait_for(ws._handle(), timeout=5)
        assert len(set(nonces)) == 2
        assert checks == [True, False, False]
    finally:
        release.set()


@pytest.mark.asyncio
async def test_watch_loop_uses_one_spare_topic_only_after_success_and_releases_it(miner):
    tw = miner
    tw.idle.channel = None
    tw.gql_request.side_effect = tw.answer
    tw.settings.join_raids = False
    task = asyncio.create_task(tw.idle.until_drops())
    try:
        await tw.watched(2)
        assert topic(tw) is None
        tw.settings.join_raids = True
        tw.unwatchable.add("one")
        tw.idle.wake()
        await tw.watched(2)
        assert topic(tw) is None
        tw.unwatchable.clear()
        tw.idle.wake()
        await tw.watched(2)
        assert topic(tw) is not None
        tw.settings.join_raids = False
        tw.idle.wake()
        assert topic(tw) is None
        tw.settings.join_raids = True
        tw.idle.wake()
        await tw.watched(2)
        assert topic(tw) is not None
        drops = object()
        tw.watching_channel.set(drops)
        assert await asyncio.wait_for(task, timeout=5) is drops
        assert topic(tw) is None and tw.events.channel is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_only_active_source_joins_once_even_after_uncertain_reply_and_restart(miner, caplog):
    tw = miner
    tw.gql_request.side_effect = TimeoutError("sensitive-details")
    await tw.events.follow(tw.current)
    callback = topic(tw)
    await tw.events.follow(tw.current)
    assert topic(tw) is callback
    await asyncio.gather(callback(raid()), callback(raid()))
    await tw.events.follow(None)
    assert topic(tw) is None
    ledger_path = tw.events.ledger.path
    tw.events = IdleEvents(tw, tw.idle)
    tw.events.ledger = IdleLedger(ledger_path)
    await tw.events.follow(tw.current)
    await topic(tw)(raid())
    tw.gql_request.assert_awaited_once()
    op = tw.gql_request.await_args.args[0]
    assert op["operationName"] == "JoinRaid"
    assert op["variables"] == {"input": {"raidID": "sample-raid"}}
    assert op.single_attempt and not op.dispatch_allowed()
    assert not GQL_OPERATIONS["JoinRaid"].single_attempt
    assert "sensitive-details" not in caplog.text and "sample-raid" not in caplog.text
    assert b"sample-raid" not in ledger_path.read_bytes()
    assert tw.idle.channel is tw.current and not tw.watching_channel.has_value()
    assert tw.settings.idle_channels == ["one", "two"]
    tw._auth_state.user_id = 43
    await tw.events.follow(tw.current)
    await topic(tw)(raid())
    assert tw.gql_request.await_count == 2


@pytest.mark.asyncio
async def test_unexpected_callback_error_cannot_expose_payload_or_replay(miner, caplog):
    await miner.events.follow(miner.current)
    miner.gql_request.side_effect = RuntimeError("private-payload")
    await topic(miner)(raid())
    await topic(miner)(raid())
    miner.gql_request.assert_awaited_once()
    assert "RuntimeError" in caplog.text and "private-payload" not in caplog.text


@pytest.mark.asyncio
async def test_removed_subscription_cannot_join_after_same_name_is_reused(miner):
    tw = miner
    await tw.events.follow(tw.current)
    old = topic(tw)
    await tw.events.follow(None)
    await tw.events.follow(tw.current)
    await old(raid())
    await tw.events.process_raid(2, raid())
    tw.gql_request.assert_not_called()
    await topic(tw)(raid())
    tw.gql_request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    None, [], 0, {}, {"type": "other", "raid": {"id": "13"}},
    {"type": "raid_go_v2", "raid": {"id": "13"}},
    *[{"type": "raid_update_v2", "raid": value} for value in [
        None, 1, [], {}, {"id": 15}, {"id": " "}, {"id": "a" * 129}, {"id": "r", "source_id": "2"},
    ]],
])
async def test_malformed_or_mismatched_update_never_spends_a_reservation(miner, message):
    await miner.events.follow(miner.current)
    await topic(miner)(message)
    miner.gql_request.assert_not_called()
    assert not miner.events.ledger.path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", [
    "disabled", "removed", "switch", "watch failed", "paused", "Drops", "ban", "logout",
    "account", "auth change", "new broadcast", "socket", "manual pick",
])
async def test_stale_or_ineligible_idle_channel_cannot_act(miner, blocker):
    tw = miner
    await tw.events.follow(tw.current)
    callback = topic(tw)
    match blocker:
        case "disabled":
            tw.settings.join_raids = False
        case "removed":
            tw.settings.idle_channels.clear()
        case "switch":
            tw.idle.channel = IdleChannel(tw, id="2", login="two", display_name="Two")
        case "watch failed":
            tw.idle.channel = None
        case "paused":
            tw.mining_time = False
        case "Drops":
            tw.watching_channel.set(object())
        case "ban":
            tw.current.update_ban_status(ban_reply({"isPermanent": True}))
        case "logout":
            tw._auth_state.logged_in = False
        case "account":
            tw._auth_state.user_id = 99
        case "auth change":
            tw._changing_auth = True
        case "new broadcast":
            tw.current.external_update(user(1, broadcast=20)["data"]["user"], [])
        case "socket":
            tw.websocket.websockets[0]._closed.set()
        case "manual pick":
            tw._manual_target_channel = object()
    await callback(raid())
    tw.gql_request.assert_not_called()
    assert not tw.events.ledger.path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("browser", [False, True])
@pytest.mark.parametrize("failure", ["late disable", "ambiguous", "raid ended", "expired"])
async def test_transport_withdraws_or_sends_exactly_once(miner, browser, failure, tmp_path, monkeypatch):
    tw = miner
    await tw.events.follow(tw.current)
    tw._state = State.IDLE
    tw.settings.proxy = ""
    auth = tw._auth_state
    auth._twitch = tw
    auth.headers = MagicMock(return_value={})
    auth.validate = AsyncMock(return_value=auth)
    auth.browser_active = browser
    http = HTTPClient(tw.settings, tw.gui, tw, ClientType.WEB)
    tw.gql_request = GQLClient(http, auth, ClientType.WEB).request
    now = [10]
    monkeypatch.setattr("src.services.idle_events.monotonic", lambda: now[0])

    async def before_send(*args):
        if failure == "late disable":
            tw.settings.join_raids = False
        elif failure == "raid ended":
            await topic(tw)({"type": "raid_go_v2", "raid": {"id": "sample-raid"}})
        elif failure == "expired":
            now[0] += 30
        return SimpleNamespace(timeout=SimpleNamespace(total=10), request=send)

    if browser:
        client = transport()
        tw._browser = imported(tmp_path, [1000], client)
        await tw._browser.install(bundle_data())
        await tw._browser.authenticate(login())
        tw._browser.authenticate = before_send
        client.request = send = AsyncMock(side_effect=SessionError("AUTH"))
    else:
        http.get_session = before_send
        send = AsyncMock(side_effect=TimeoutError())
    await topic(tw)(raid())
    await topic(tw)(raid())
    if failure == "ambiguous":
        send.assert_awaited_once()
        if not browser:
            assert send.await_args.kwargs["allow_redirects"] is False
    else:
        send.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["evicted", "disable", "switch"])
async def test_inflight_request_drains_and_199_drop_slots_survive(miner, stop):
    tw = miner
    pool = tw.websocket
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def busy(op):
        assert op.dispatch_allowed()
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            assert not op.dispatch_allowed()
            stopped.set()

    tw.gql_request.side_effect = busy
    await tw.events.follow(tw.current)
    ws = pool.websockets[0]
    ws._handle_message({"data": {"topic": "raid.1", "message": json.dumps(raid())}})
    await asyncio.wait_for(entered.wait(), timeout=5)
    if stop == "evicted":
        assert MAX_CHANNELS == 199
        required = [WebsocketTopic("User", name, 42, AsyncMock()) for name in ("Drops", "Notifications")]
        required += [
            WebsocketTopic("Channel", name, i, AsyncMock()) for i in range(MAX_CHANNELS)
            for name in ("StreamUpdate", "StreamState")
        ]
        pool.add_topics(required)
        assert set(map(str, required)) == {name for ws in pool.websockets for name in ws.topics}
        await tw.events.follow(tw.current)
    elif stop == "disable":
        tw.settings.join_raids = False
        tw.events.cancel()
        await tw.events.follow(tw.current)
    else:
        await tw.events.follow(None)
    assert stopped.is_set() and topic(tw) is None
    assert not tw.events._tasks


@pytest.mark.asyncio
async def test_confirmed_offline_source_stops_before_another_channels_ban_lookup(miner):
    tw = miner
    await tw.events.follow(tw.current)
    old = topic(tw)
    entered, release = asyncio.Event(), asyncio.Event()

    async def bans(channels):
        entered.set()
        await release.wait()

    tw._channel_service.update_idle_bans = bans
    tw.gql_request.return_value = [user(1, live=False), user(2)]
    refresh = asyncio.create_task(tw.idle._live_channels(tw.settings.idle_channels, [tw.current]))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        await old(raid())
        assert tw.gql_request.await_count == 1
        assert topic(tw) is None
    finally:
        release.set()
        await refresh


@pytest.mark.asyncio
async def test_pause_then_resume_cannot_revalidate_a_queued_raid(miner):
    tw = miner
    tw._manual_excluded_game = None
    tw.manual_channels = MagicMock()
    tw._paused = False
    tw._pause_revision = 0
    tw._resume_at = tw._pause_deadline = None
    tw._schedule_changed = asyncio.Event()
    tw.pause_info = MagicMock()
    tw.is_mining_time = lambda: Twitch.is_mining_time(tw)
    await tw.events.follow(tw.current)
    entered, release = asyncio.Event(), asyncio.Event()

    async def queued(op):
        entered.set()
        await release.wait()

    tw.gql_request.side_effect = queued
    callback = topic(tw)
    task = asyncio.create_task(callback(raid()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        allowed = tw.gql_request.await_args.args[0].dispatch_allowed
        assert allowed()
        Twitch.set_paused(tw, True)
        assert not allowed()
        Twitch.set_paused(tw, False)
        assert not allowed()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    await callback(raid("late"))
    tw.gql_request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    {}, {"message": "x"}, {"message": []}, {"message": None}, {"message": "[" * 10000 + "]" * 10000},
])
async def test_malformed_raid_cannot_discard_later_drop_in_same_batch(miner, bad):
    tw = miner
    drops = AsyncMock()
    tw.websocket.add_topics([WebsocketTopic("User", "Drops", 42, drops)])
    await tw.events.follow(tw.current)
    ws = tw.websocket.websockets[0]

    async def gather(messages, timeout):
        messages.extend([
            {"type": "MESSAGE", "data": {"topic": "raid.1", **bad}},
            {"type": "MESSAGE", "data": {"topic": "user-drop-events.42", "message": "{}"}},
        ])

    ws._gather_recv = gather
    await ws._handle_recv()
    await asyncio.gather(*ws._callback_tasks)
    drops.assert_awaited_once_with(42, {})
    tw.gql_request.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("end", [
    {"type": "raid_go_v2", "raid": {"id": "old", "source_id": "1"}},
    {"type": "raid_cancel_v2", "raid": {"id": "new", "source_id": "2"}},
])
async def test_unrelated_terminal_event_does_not_cancel_current_raid(miner, end):
    await miner.events.follow(miner.current)
    callback = topic(miner)
    await asyncio.gather(callback(raid("new")), callback(end))
    miner.gql_request.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_received_after_explicit_raid_end_is_ignored(miner):
    await miner.events.follow(miner.current)
    callback = topic(miner)
    await callback({"type": "raid_cancel_v2", "raid": {"id": "old"}})
    await callback(raid("old"))
    miner.gql_request.assert_not_called()
    await callback(raid("new"))
    miner.gql_request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["refresh", "terminal queued", "corrupt"])
async def test_queued_join_withdrawn_as_soon_as_terminal_or_uncertain_event_arrives(miner, interruption):
    tw = miner
    await tw.events.follow(tw.current)
    entered, release = asyncio.Event(), asyncio.Event()

    async def queued(op):
        entered.set()
        await release.wait()

    tw.gql_request.side_effect = queued
    task = asyncio.create_task(topic(tw)(raid()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        allowed = tw.gql_request.await_args.args[0].dispatch_allowed
        assert allowed()
        terminal = {"type": "raid_cancel_v2", "raid": {"id": "sample-raid"}}
        if interruption == "refresh":
            tw._state_change.set()
            await topic(tw)(terminal)
            tw._state_change.clear()
        else:
            raw = "invalid" if interruption == "corrupt" else json.dumps(terminal)
            tw.websocket.websockets[0]._handle_message({"data": {"topic": "raid.1", "message": raw}})
        # Do not yield to the callback queue here. The transport could run first.
        assert not allowed()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_subscriptions_separate_optional_and_required_requests_even_on_reconnect(miner):
    tw = miner
    tw.get_auth = AsyncMock(return_value=SimpleNamespace(access_token="sample"))
    core = [WebsocketTopic("User", name, 42, AsyncMock()) for name in ("Drops", "Notifications")]
    core.extend(WebsocketTopic("Channel", "StreamState", i, AsyncMock()) for i in range(12))
    tw.websocket.add_topics(core)
    await tw.events.follow(tw.current)
    ws = tw.websocket.websockets[0]
    ws.send = AsyncMock()
    for action in ("LISTEN", "UNLISTEN"):
        await ws._handle_topics()
        messages = [call.args[0] for call in ws.send.await_args_list]
        assert all(msg["type"] == action for msg in messages)
        batches = [msg["data"]["topics"] for msg in messages]
        assert all(1 <= len(batch) <= 10 for batch in batches)
        assert ["raid.1"] in batches
        assert {topic for batch in batches for topic in batch} == {"raid.1", *map(str, core)}
        ws.send.reset_mock()
        if action == "LISTEN":
            # Keep this socket alive while removing the subscribed groups together.
            tw.websocket.add_topics([WebsocketTopic("Channel", "StreamState", 999, AsyncMock())])
            await ws._handle_topics()
            ws.send.reset_mock()
            tw.websocket.remove_topics(["raid.1", *map(str, core)])


@pytest.mark.asyncio
async def test_batch_received_during_resubscribe_does_not_rebind_a_stale_raid(miner):
    tw = miner
    tw.websocket.add_topics([WebsocketTopic("User", "Drops", 42, AsyncMock())])
    await tw.events.follow(tw.current)
    ws = tw.websocket.websockets[0]

    async def gather(messages, timeout):
        messages.append({"type": "MESSAGE", "data": {"topic": "raid.1", "message": json.dumps(raid())}})
        await tw.events.follow(None)
        await tw.events.follow(tw.current)

    ws._gather_recv = gather
    previous = topic(tw)
    await ws._handle_recv()
    assert topic(tw) is not previous
    assert not ws._callback_tasks
    tw.gql_request.assert_not_called()


@pytest.mark.asyncio
async def test_lost_socket_cancels_raid_but_preserves_drop_callback(miner, caplog):
    tw = miner
    tw.wait_until_login = AsyncMock()
    entered, stopped, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def join(op):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def on_drop(target, message):
        await stopped.wait()
        finished.set()

    tw.gql_request.side_effect = join
    tw.websocket.add_topics([WebsocketTopic("User", "Drops", 42, on_drop)])
    await tw.events.follow(tw.current)
    ws = tw.websocket.websockets[0]
    raw = {"type": "MESSAGE", "data": {"topic": "raid.1", "message": json.dumps(raid())}}

    async def connect(*args, **kwargs):
        yield SimpleNamespace(close_code=1000, receive=AsyncMock(side_effect=[
            aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, b"sample-raid", ""),
            aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps({**raw, "type": "EVENT"}), ""),
            aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps(raw), ""), TimeoutError(),
        ]))

    async def ping():
        if ws._callback_tasks:
            await entered.wait()
            raise WebsocketClosed(received=True)
        ws._handle_message({"data": {"topic": "user-drop-events.42", "message": "{}"}})

    ws._backoff_connect = connect
    ws._handle_ping = ping
    ws._handle_topics = AsyncMock()
    with caplog.at_level("DEBUG", logger="TwitchDrops.websocket"):
        await asyncio.wait_for(ws._handle(), timeout=5)
    await asyncio.wait_for(finished.wait(), timeout=5)
    assert stopped.is_set()
    assert "sample-raid" not in caplog.text and "untouched" not in caplog.text


@pytest.mark.asyncio
async def test_corrupt_or_unwritable_ledger_blocks_actions(miner, tmp_path):
    tw = miner
    await tw.events.follow(tw.current)
    for content in (b"broken", b""):
        tw.events.ledger.path.write_bytes(content)
        await topic(tw)(raid(f"sample-{len(content)}"))
        assert tw.events.ledger.path.read_bytes() == content
    tw.events.ledger = IdleLedger(tmp_path / "missing" / "idle.sqlite3")
    await topic(tw)(raid("sample-missing"))
    tw.gql_request.assert_not_called()


@pytest.mark.asyncio
async def test_ledger_scope_atomicity_and_cancellation(tmp_path, monkeypatch):
    path = tmp_path / "ledger.sqlite3"
    ledger = IdleLedger(path)
    assert all(await asyncio.gather(
        ledger.reserve("raid", 42, "a"), ledger.reserve("other", 42, "a"),
    ))
    results = await asyncio.gather(*(ledger.reserve("raid", 42, "b") for _ in range(3)))
    assert results.count(True) == 1
    assert not await ledger.reserve("other", 42, "a")
    assert await ledger.reserve("raid", 43, "a")
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    reserve = ledger._reserve

    def blocked(key):
        loop.call_soon_threadsafe(entered.set)
        release.wait(5)
        return reserve(key)

    monkeypatch.setattr(ledger, "_reserve", blocked)
    task = asyncio.create_task(ledger.reserve("raid", 42, "c"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await IdleLedger(path).reserve("raid", 42, "c")


@pytest.mark.asyncio
async def test_opt_in_is_strict_separate_and_wakes_only_after_persistence(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    assert Settings().join_raids is False
    path.write_text('{"join_raids": "true", "join_chat": true, "join_chat_revision": 0}', encoding="utf-8")
    settings = Settings()
    assert settings.join_raids is False and settings.join_chat is True
    changed, wake = MagicMock(), MagicMock()
    manager = SettingsManager(
        AsyncMock(), settings, MagicMock(), on_change=changed, on_idle_change=wake, instance_id="a" * 32,
    )
    monkeypatch.setattr(web_app, "gui_manager", SimpleNamespace(settings=manager))
    with pytest.raises(ValueError):
        SettingsUpdate(join_raids=1)
    with pytest.raises(ValueError):
        manager.update_settings({"join_chat": False, "join_raids": None})
    assert settings.join_chat is True
    with pytest.raises(web_app.HTTPException) as stale:
        await web_app.update_settings(SettingsUpdate(join_raids=True, idle_instance_id="b" * 32))
    assert stale.value.status_code == 422 and not settings.join_raids
    reply = await web_app.update_settings(SettingsUpdate(join_raids=True, idle_instance_id="a" * 32))
    assert reply["settings"]["join_raids"] is True and Settings().join_raids is True
    assert settings.join_raids_revision == 1 and settings.join_chat_revision == 0
    changed.assert_not_called()
    wake.assert_called_once_with()
    with monkeypatch.context() as patch:
        patch.setattr(Settings, "save", MagicMock(side_effect=OSError))
        with pytest.raises(OSError):
            manager.update_settings({"join_chat": False, "join_raids": False})
    assert settings.join_raids and settings.join_chat and settings.join_raids_revision == 1
    wake.assert_called_once_with()
    manager.update_settings({"join_raids": False})
    assert Settings().join_chat and not Settings().join_raids and settings.join_raids_revision == 2
    assert wake.call_count == 2


@pytest.mark.parametrize("revision", [-1, 2**53, False, "1", None])
def test_invalid_consent_revision_cannot_hide_an_enabled_setting(tmp_path, monkeypatch, revision):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"join_raids": True, "join_raids_revision": revision}), encoding="utf-8")
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    settings = Settings()
    assert settings.join_raids is False and settings.join_raids_revision == 0


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_raid_and_chat_writes_are_independent_and_rollback_separately():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveBooleanSetting", "saveAdvancedSetting"],
        PRIORITY_SETUP + r"""
const raid = document.getElementById('join-raids');
const chat = document.getElementById('join-chat');
const initial = {games_to_watch: [], join_chat:false, join_chat_revision:0, join_raids:false, join_raids_revision:0};
updateSettingsUI(initial, true);
assert.equal(raid.disabled, false);
assert.equal(raid.checked, false);
const writes = [], finish = [];
global.fetch = (url, options) => new Promise(resolve => {
    writes.push(JSON.parse(options.body));
    finish.push(settings => resolve({ok:!!settings, json:async()=>({success:true, settings})}));
});
(async () => {
    raid.checked = chat.checked = true;
    const saveR = saveAdvancedSetting('join_raids');
    const saveC = saveAdvancedSetting('join_chat');
    assert.ok(raid.disabled && chat.disabled);
    finish[1]({...initial,join_chat:true,join_chat_revision:1});
    await saveC;
    assert.ok(raid.disabled && raid.checked && !chat.disabled && chat.checked);
    finish[0]({...initial,join_raids:true,join_raids_revision:1});
    await saveR;
    updateSettingsUI(initial, true);
    assert.ok(raid.checked && chat.checked);
    assert.deepEqual(writes,[{join_raids:true},{join_chat:true}]);
    raid.checked = false;
    const failed = saveAdvancedSetting('join_raids');
    finish[2](null);
    await failed;
    assert.ok(raid.checked && chat.checked && !raid.disabled);
    assert.equal(document.getElementById('join-raids-error').hidden, false);
    assert.equal(document.getElementById('join-chat-error').hidden, true);
    state.pauseInstance = 'a'.repeat(32);
    updateSettingsUI({...initial,idle_instance_id:state.pauseInstance}, true);
    assert.ok(!raid.checked && !chat.checked);
    raid.checked = true;
    const stale = saveAdvancedSetting('join_raids');
    assert.deepEqual(writes[3], {join_raids:true,idle_instance_id:state.pauseInstance});
    state.pauseInstance = 'b'.repeat(32);
    updateSettingsUI({...initial,idle_instance_id:state.pauseInstance}, true);
    finish[3]({...initial,join_raids:true,join_raids_revision:7,idle_instance_id:'a'.repeat(32)});
    await stale;
    assert.ok(!raid.checked && !raid.disabled && !chat.checked);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )
