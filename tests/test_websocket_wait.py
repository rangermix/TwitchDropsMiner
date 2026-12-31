"""The PubSub handler sleeps while idle and still reacts to every event in time."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from time import monotonic
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.config import WebsocketTopic
from src.websocket import websocket as module
from src.websocket.websocket import Websocket


class PubSub:
    """A local PubSub edge that records what each connection sends."""

    def __init__(self):
        self.answer_ping = True
        self.close_delay = 0
        self.connections = []
        self.received = []
        self.changed = asyncio.Event()

    async def handle(self, request):
        ws = web.WebSocketResponse(autoclose=False)
        await ws.prepare(request)
        self.connections.append(ws)
        self.changed.set()
        async for raw in ws:
            message = json.loads(raw.data)
            self.received.append((len(self.connections), monotonic(), message))
            self.changed.set()
            if message["type"] == "PING" and self.answer_ping:
                await ws.send_json({"type": "PONG"})
        await asyncio.sleep(self.close_delay)  # returning answers the client's close
        return ws

    def sent(self, kind, connection=1):
        return [(at, message) for number, at, message in self.received
                if number == connection and message["type"] == kind]

    async def until(self, condition, timeout=3.0):
        async with asyncio.timeout(timeout):
            while not condition():
                self.changed.clear()
                await self.changed.wait()

    async def publish(self, topic, payload):
        await self.connections[-1].send_json(
            {"type": "MESSAGE", "data": {"topic": str(topic), "message": json.dumps(payload)}}
        )


@asynccontextmanager
async def connected():
    """Yield a started Websocket and its local server."""
    pubsub = PubSub()
    app = web.Application()
    app.router.add_get("/", pubsub.handle)

    async def result(value):
        return value

    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        local = SimpleNamespace(
            ws_connect=lambda _url, proxy: session.ws_connect(server.make_url("/"), proxy=proxy)
        )
        twitch = SimpleNamespace(
            gui=MagicMock(), diagnostics=MagicMock(), settings=SimpleNamespace(proxy=""),
            wait_until_login=lambda: result(True), get_session=lambda: result(local),
            get_auth=lambda: result(SimpleNamespace(access_token="token")),
        )
        socket = Websocket(SimpleNamespace(_twitch=twitch), 0)
        await socket.start()
        try:
            yield socket, pubsub
        finally:
            await socket.stop()
            for ws in pubsub.connections:
                await ws.close()


def topic(number, received=None):
    async def process(_target, message):
        if received is not None:
            received.append(message)

    return WebsocketTopic("Channel", "StreamState", number, process)


async def settle():
    """Let the first PING, its PONG and the silence after them pass."""
    await asyncio.sleep(0.8)


@pytest.mark.asyncio
async def test_idle_connection_does_not_poll(monkeypatch):
    rounds = []
    handle_ping = Websocket._handle_ping

    async def counted(self):
        rounds.append(monotonic())
        await handle_ping(self)

    monkeypatch.setattr(Websocket, "_handle_ping", counted)
    async with connected():
        await asyncio.sleep(2.6)
        assert len(rounds) <= 2  # one for the PING, one for its PONG; polling makes at least five


@pytest.mark.asyncio
async def test_burst_of_topic_changes_goes_out_together_and_in_time():
    async with connected() as (socket, pubsub):
        await settle()
        socket.add_topics({topic(1)})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        await settle()

        socket.add_topics({topic(2)})
        deadline = socket._recv_timeout.when()
        await asyncio.sleep(0.1)
        socket.remove_topics({str(topic(1))})
        socket.add_topics({topic(n) for n in range(3, 15)})
        assert socket._recv_timeout.when() == deadline
        await pubsub.until(lambda: len(pubsub.sent("LISTEN")) == 3)

        # 13 added topics fit in two LISTEN messages of at most ten.
        batches = [message["data"]["topics"] for _at, message in pubsub.sent("LISTEN")[1:]]
        assert sorted(map(len, batches)) == [3, 10]
        assert {name for batch in batches for name in batch} == {str(topic(n)) for n in range(2, 15)}
        [(_at, unlisten)] = pubsub.sent("UNLISTEN")
        assert unlisten["data"]["topics"] == [str(topic(1))]


@pytest.mark.asyncio
async def test_topic_changed_while_sending_is_not_left_until_the_next_wake():
    async with connected() as (socket, pubsub):
        await settle()
        get_auth = socket._twitch.get_auth

        async def slow_auth():
            auth = await get_auth()
            # The handler has already read its topics when this second one arrives.
            asyncio.get_running_loop().call_soon(socket.add_topics, {topic(2)})
            socket._twitch.get_auth = get_auth
            return auth

        async def slow_send(message, _send=socket.send):
            await asyncio.sleep(0.05)
            await _send(message)

        socket._twitch.get_auth = slow_auth
        socket.send = slow_send
        socket.add_topics({topic(1)})
        await pubsub.until(lambda: len(pubsub.sent("LISTEN")) == 2)
        assert [m["data"]["topics"] for _at, m in pubsub.sent("LISTEN")] == [
            [str(topic(1))], [str(topic(2))],
        ]


@pytest.mark.asyncio
async def test_message_arriving_just_before_the_wait_is_not_left_until_the_next_wake():
    received = []
    async with connected() as (socket, pubsub):
        watched = topic(1, received)
        socket.add_topics({watched})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        await settle()
        send = socket.send

        async def send_then_receive(message):
            await send(message)
            # The handler starts its wait right after this, with the message already queued.
            socket._ws.get_with_default(None)._reader.feed_data(aiohttp.WSMessage(
                aiohttp.WSMsgType.TEXT,
                json.dumps({"type": "MESSAGE", "data": {"topic": str(watched), "message": '{"n": 1}'}}),
                None,
            ), 0)

        socket.send = send_then_receive
        socket.add_topics({topic(2)})
        async with asyncio.timeout(3):
            while not received:
                await asyncio.sleep(0.05)
        assert received == [{"n": 1}]


@pytest.mark.asyncio
async def test_message_during_a_topic_change_is_delivered_once():
    received = []
    async with connected() as (socket, pubsub):
        watched = topic(1, received)
        socket.add_topics({watched})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        await settle()

        await pubsub.publish(watched, {"n": 1})
        socket.add_topics({topic(2)})
        await pubsub.publish(watched, {"n": 2})
        await pubsub.until(lambda: len(pubsub.sent("LISTEN")) == 2)
        await asyncio.sleep(0)
        assert received == [{"n": 1}, {"n": 2}]


@pytest.mark.asyncio
async def test_message_in_the_loop_round_that_ends_the_wait_is_kept():
    received = []
    async with connected() as (socket, pubsub):
        watched = topic(1, received)
        socket.add_topics({watched})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        await settle()

        # The deadline passes, and aiohttp queues a message before the handler has noticed.
        socket._recv_timeout.reschedule(0)
        # A change in that same round must not touch the expired wait.
        loop = asyncio.get_running_loop()
        changed = loop.create_future()
        loop.call_soon(lambda: changed.set_result(socket.add_topics({topic(2)})))
        socket._ws.get_with_default(None)._reader.feed_data(aiohttp.WSMessage(
            aiohttp.WSMsgType.TEXT,
            json.dumps({"type": "MESSAGE", "data": {"topic": str(watched), "message": '{"n": 1}'}}),
            None,
        ), 0)
        await pubsub.until(lambda: len(pubsub.sent("LISTEN")) == 2)
        async with asyncio.timeout(3):
            while not received:
                await asyncio.sleep(0.05)
        assert changed.done()
        assert received == [{"n": 1}]


@pytest.mark.asyncio
async def test_messages_are_gathered_until_silence(monkeypatch):
    monkeypatch.setattr(module, "SILENCE", 1.5)  # a slow machine can pause for half a second
    received = []
    async with connected() as (socket, pubsub):
        watched = topic(1, received)
        socket.add_topics({watched})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        await settle()
        for number in range(4):
            await pubsub.publish(watched, {"n": number})
            await asyncio.sleep(0.1)
            assert received == []
        async with asyncio.timeout(3):
            while len(received) < 4:
                await asyncio.sleep(0.05)
        assert received == [{"n": number} for number in range(4)]


@pytest.mark.asyncio
async def test_ping_repeats_and_its_pong_keeps_the_connection(monkeypatch):
    monkeypatch.setattr(module, "PING_INTERVAL", timedelta(seconds=1))
    monkeypatch.setattr(module, "PING_TIMEOUT", timedelta(seconds=0.9))
    async with connected() as (_socket, pubsub):
        await pubsub.until(lambda: len(pubsub.sent("PING")) == 3, timeout=5)
        times = [at for at, _message in pubsub.sent("PING")]
        assert all(0.7 < later - earlier < 1.9 for earlier, later in zip(times, times[1:], strict=False))
        assert len(pubsub.connections) == 1


@pytest.mark.asyncio
async def test_missing_pong_reconnects_and_listens_again(monkeypatch):
    monkeypatch.setattr(module, "PING_TIMEOUT", timedelta(seconds=1))
    async with connected() as (socket, pubsub):
        pubsub.answer_ping = False
        socket.add_topics({topic(1)})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        socket._next_ping = 0
        socket.request_reconnect()
        await pubsub.until(lambda: len(pubsub.connections) == 2)
        opened = monotonic()
        # The second connection answers no PING, so a third one has to replace it.
        await pubsub.until(lambda: len(pubsub.connections) == 3, timeout=4)
        assert 0.9 < monotonic() - opened < 2.5
        await pubsub.until(lambda: pubsub.sent("LISTEN", connection=3))


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", [
    "server_close", "lost", "reconnect_message", "requested", "requested_while_sending",
])
async def test_reconnects_at_once_while_idle(cause):
    async with connected() as (socket, pubsub):
        socket.add_topics({topic(1)})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        await settle()
        started = monotonic()
        server = pubsub.connections[0]
        if cause == "server_close":
            await server.send_frame(b"\x03\xe8", aiohttp.WSMsgType.CLOSE)
        elif cause == "lost":
            server._req.transport.abort()
        elif cause == "reconnect_message":
            await server.send_json({"type": "RECONNECT"})
        elif cause == "requested":
            socket.request_reconnect()
        else:
            get_auth = socket._twitch.get_auth

            async def interrupted_auth():
                socket._twitch.get_auth = get_auth
                socket.request_reconnect()
                return await get_auth()

            socket._twitch.get_auth = interrupted_auth
            socket.add_topics({topic(2)})
        await pubsub.until(lambda: pubsub.sent("LISTEN", connection=2))
        assert monotonic() - started < 3  # an idle wait lasts 30 seconds
        assert len(pubsub.connections) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("answers_ping", [True, False])
async def test_stop_while_idle_does_not_wait_for_a_silent_server(answers_ping):
    async with connected() as (socket, pubsub):
        pubsub.answer_ping = answers_ping
        socket.add_topics({topic(1)})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        await settle()
        handler = socket._handle_task
        started = monotonic()
        await socket.stop()
        assert monotonic() - started < 1.5
        assert handler.done() and not handler.cancelled()
        assert len(pubsub.connections) == 1


@pytest.mark.asyncio
async def test_stop_with_a_pending_change_and_a_slow_close_does_not_reconnect():
    async with connected() as (socket, pubsub):
        # The answer comes after the wait for the topic change ends.
        pubsub.close_delay = 1
        socket.add_topics({topic(1)})
        await socket.stop()
        assert len(pubsub.connections) == 1
        assert not socket.connected


@pytest.mark.asyncio
async def test_cancelling_an_idle_handler_ends_it_and_later_changes_are_harmless():
    async with connected() as (socket, pubsub):
        await settle()
        handler = socket._handle_task
        handler.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(handler, 3)
        socket.add_topics({topic(1)})
        socket.remove_topics({str(topic(1))})
        socket.request_reconnect()
        assert len(pubsub.connections) == 1
        assert not socket.connected


@pytest.mark.asyncio
async def test_retired_idle_socket_stops_at_once_and_leaves_its_status_slot_alone():
    async with connected() as (socket, pubsub):
        socket.add_topics({topic(1)})
        await pubsub.until(lambda: pubsub.sent("LISTEN"))
        await settle()
        handler = socket._handle_task
        status = socket._ws_gui
        socket.retire()
        status.update.reset_mock()
        started = monotonic()
        socket.remove_topics({str(topic(1))})
        await socket.stop(remove=True)
        assert monotonic() - started < 1.5
        assert handler.done() and not handler.cancelled()
        assert len(pubsub.connections) == 1
        status.update.assert_not_called()
        status.remove.assert_called_once()


@pytest.mark.asyncio
async def test_suspend_is_noticed_within_the_idle_limit(monkeypatch):
    # The loop's clock stands still while Linux is suspended, but the wall clock moves on.
    monkeypatch.setattr(module, "MAX_IDLE", 0.4)
    async with connected() as (_socket, pubsub):
        await settle()
        assert len(pubsub.sent("PING")) == 1
        real_time = module.time
        monkeypatch.setattr(module, "time", lambda: real_time() + 3600)
        await pubsub.until(lambda: len(pubsub.sent("PING")) == 2)
