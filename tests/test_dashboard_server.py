"""The dashboard server sleeps while idle, and still leaves at once when asked."""

import asyncio
import signal
import threading
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime

import pytest
import socketio
import uvicorn

from src.web import app as webapp
from src.web.app import DashboardServer


async def respond(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


@asynccontextmanager
async def serving(interval=60, app=respond):
    """Serve with a tick so slow that only an exit request can end the server in time."""
    server = DashboardServer(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", ws="none", log_config=None))
    server.DATE_HEADER_INTERVAL = interval
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(0.01)
        yield server, task
    finally:
        server.request_exit()
        await asyncio.wait_for(task, 5)


async def get(server):
    port = server.servers[0].sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"GET / HTTP/1.1\r\nHost: test\r\nConnection: close\r\n\r\n")
    response = (await reader.read()).decode()
    writer.close()
    return response


@pytest.mark.asyncio
async def test_exit_request_ends_an_idle_server_at_once():
    async with serving() as (server, task):
        assert (await get(server)).startswith("HTTP/1.1 200 OK")
        server.request_exit()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_signal_ends_an_idle_server_and_reaches_the_previous_handler():
    received = []
    original = signal.signal(signal.SIGTERM, lambda sig, frame: received.append(sig))
    try:
        async with serving() as (_, task):
            # From a thread, so that the signal arrives while the idle loop sleeps.
            if hasattr(signal, "pthread_kill"):
                main = threading.main_thread().ident
                timer = threading.Timer(0.2, signal.pthread_kill, (main, signal.SIGTERM))
            else:
                timer = threading.Timer(0.2, signal.raise_signal, (signal.SIGTERM,))
            timer.start()
            try:
                await asyncio.wait_for(task, 5)
            finally:
                timer.cancel()
                timer.join()
    finally:
        signal.signal(signal.SIGTERM, original)
    assert received == [signal.SIGTERM]


@pytest.mark.asyncio
@pytest.mark.parametrize("by_signal", [False, True])
async def test_exit_between_the_check_and_the_wait_is_not_lost(monkeypatch, by_signal):
    on_tick = DashboardServer.on_tick
    checks = []

    async def exit_after_check(self, counter):
        should_exit = await on_tick(self, counter)
        checks.append(should_exit)
        if not should_exit:
            if by_signal:
                signal.raise_signal(signal.SIGTERM)
            else:
                self.request_exit()
        return should_exit

    monkeypatch.setattr(DashboardServer, "on_tick", exit_after_check)
    original = signal.signal(signal.SIGTERM, lambda sig, frame: None)
    try:
        async with serving() as (_, task):
            await asyncio.wait_for(task, 5)
    finally:
        signal.signal(signal.SIGTERM, original)
    assert checks == [False, True]


@pytest.mark.asyncio
async def test_repeated_signal_does_not_wait_for_an_open_request():
    async def never_respond(scope, receive, send):
        requested.set()
        await asyncio.Event().wait()

    requested = asyncio.Event()
    received = []
    original = signal.signal(signal.SIGINT, lambda sig, frame: received.append(sig))
    try:
        async with serving(app=never_respond) as (server, task):
            port = server.servers[0].sockets[0].getsockname()[1]
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET / HTTP/1.1\r\nHost: test\r\n\r\n")
            await asyncio.wait_for(requested.wait(), 5)
            signal.raise_signal(signal.SIGINT)
            await asyncio.sleep(0.5)
            assert not task.done()
            signal.raise_signal(signal.SIGINT)
            # wait_closed() still needs the connection itself to go away.
            writer.close()
            await asyncio.wait_for(task, 5)
            assert server.force_exit
    finally:
        signal.signal(signal.SIGINT, original)
    assert received == [signal.SIGINT, signal.SIGINT]


@pytest.mark.asyncio
async def test_cancelling_an_idle_server_ends_it():
    server = DashboardServer(
        uvicorn.Config(respond, host="127.0.0.1", port=0, lifespan="off", ws="none", log_config=None))
    server.DATE_HEADER_INTERVAL = 60
    task = asyncio.create_task(server.serve())
    async with asyncio.timeout(5):
        while not server.started:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await server.shutdown()


@pytest.mark.asyncio
async def test_idle_server_ticks_only_for_the_date_header(monkeypatch):
    assert DashboardServer.DATE_HEADER_INTERVAL == 1
    ticks = []
    on_tick = DashboardServer.on_tick

    async def counting_tick(self, counter):
        ticks.append(counter)
        return await on_tick(self, counter)

    monkeypatch.setattr(DashboardServer, "on_tick", counting_tick)
    async with serving():
        await asyncio.sleep(0.5)
        assert len(ticks) == 1


@pytest.mark.asyncio
async def test_date_header_follows_the_clock(monkeypatch):
    clock = [1_000_000_000]
    monkeypatch.setattr("uvicorn.server.time.time", lambda: clock[0])
    async with serving(interval=0.01) as (server, _):
        for expected in (1_000_000_000, 1_000_000_061):
            clock[0] = expected
            await asyncio.sleep(0.1)
            date = next(line for line in (await get(server)).splitlines() if line.startswith("date: "))
            assert parsedate_to_datetime(date.removeprefix("date: ")).timestamp() == expected


@pytest.mark.asyncio
async def test_shutdown_while_a_signal_already_stops_the_server():
    original = signal.signal(signal.SIGTERM, lambda sig, frame: None)
    try:
        task = asyncio.create_task(webapp.run_server(host="127.0.0.1", port=0))
        async with asyncio.timeout(5):
            while not (webapp._server_instance and webapp._server_instance.started):
                await asyncio.sleep(0.01)
            server = webapp._server_instance
            signal.raise_signal(signal.SIGTERM)
            while server.servers[0].is_serving():
                await asyncio.sleep(0.01)
            # uvicorn finishes 0.1 seconds after it stops listening, so in the middle of this call.
            await asyncio.sleep(0.05)
            await webapp.shutdown_server()
            await task
        assert webapp._server_instance is None
    finally:
        signal.signal(signal.SIGTERM, original)


@pytest.mark.asyncio
@pytest.mark.parametrize("by_signal", [False, True])
async def test_last_lines_reach_an_open_dashboard(monkeypatch, by_signal):
    sio = socketio.AsyncServer(async_mode="asgi")
    received = []
    client = socketio.AsyncClient(reconnection=False)
    client.on("console_output", received.append)
    server = DashboardServer(
        uvicorn.Config(socketio.ASGIApp(sio), host="127.0.0.1", port=0, lifespan="off", log_config=None))
    server.DATE_HEADER_INTERVAL = 60
    monkeypatch.setattr(webapp, "_server_instance", server)
    original = signal.signal(signal.SIGTERM, lambda sig, frame: None)
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(0.01)
            port = server.servers[0].sockets[0].getsockname()[1]
            await client.connect(f"http://127.0.0.1:{port}", transports=["websocket"])
            if by_signal:
                # The miner prints its last lines in reaction to the signal.
                signal.raise_signal(signal.SIGTERM)
                await asyncio.sleep(0)
            emits = [asyncio.create_task(sio.emit("console_output", line)) for line in ("error", "exiting")]
            if not by_signal:
                await webapp.shutdown_server()
            await task
            await asyncio.gather(*emits)
            await client.wait()
    finally:
        try:
            await client.disconnect()
            server.request_exit()
            await asyncio.wait_for(task, 5)
        finally:
            signal.signal(signal.SIGTERM, original)
    assert received == ["error", "exiting"]
