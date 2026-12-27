"""The miner's aiohttp paths speak SOCKS5 for a socks5:// or socks5h:// proxy setting."""

import asyncio
import contextlib
import ssl
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp_socks import ProxyConnector

from src.api.http_client import HTTPClient
from src.auth.imported_session import SessionTransport, _TransientRequest
from src.config import ClientType
from src.utils import proxy_connector, request_proxy, socks_proxy


@pytest.mark.parametrize(("setting", "socks"), [
    ("socks5://proxy.test:1080", True),
    ("socks5h://proxy.test:1080", True),
    ("SOCKS5://proxy.test:1080", True),
    ("socks5://user:pass@example.com:1080", True),
    ("socks5h://[2001:db8::1]:1080", True),
    # Unusable SOCKS URLs stay per-request proxies, where aiohttp rejects them.
    ("socks5://proxy.test", False),
    ("socks5://:1080", False),
    ("socks5://proxy.test:0", False),
    ("socks5://proxy.test:99999", False),
    ("socks5://[::1", False),
    ("http://proxy.test:8080", False),
    ("https://proxy.test:8443", False),
    ("socks4://proxy.test:1080", False),
    ("socks4a://proxy.test:1080", False),
    ("socks://proxy.test:1080", False),
    ("proxy.test:1080", False),
    ("http://socks5.test:1080", False),
    ("", False),
    (None, False),
])
def test_only_socks5_settings_move_into_the_connector(setting, socks):
    assert socks_proxy(setting) == (setting if socks else None)
    assert request_proxy(setting) == (None if socks or not setting else setting)


@pytest.mark.asyncio
async def test_socks_connector_resolves_at_the_proxy_and_decodes_credentials():
    connector = proxy_connector("socks5://synthetic%40user:synthetic%3Apass@example.com:1081", limit=7)
    try:
        assert isinstance(connector, ProxyConnector) and connector.limit == 7
        assert (connector._proxy_host, connector._proxy_port, connector._rdns) == ("example.com", 1081, True)
        assert (connector._proxy_username, connector._proxy_password) == ("synthetic@user", "synthetic:pass")
    finally:
        await connector.close()
    assert proxy_connector("http://proxy.test:8080") is None
    assert proxy_connector(None) is None
    assert proxy_connector("socks5://:1080") is None


async def failing_socks5_server(mode: str) -> asyncio.Server:
    """A SOCKS5 server that refuses every destination, or never answers."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if mode == "silent":
            await asyncio.sleep(30)
            return
        _version, methods = await reader.readexactly(2)
        await reader.readexactly(methods)
        writer.write(b"\x05\x00")
        await reader.read(262)
        writer.write(b"\x05\x04\x00\x01" + bytes(6))  # host unreachable
        await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "error"), [
    ("refuse", aiohttp.ClientConnectorError),
    ("silent", aiohttp.ConnectionTimeoutError),
    ("down", aiohttp.ClientConnectorError),
])
async def test_socks_failures_raise_errors_the_retry_loops_handle(mode, error):
    # request(), the websocket backoff and SessionTransport catch these aiohttp types;
    # aiohttp-socks' own exceptions subclass only Exception and would escape them.
    server = await failing_socks5_server(mode)
    port = server.sockets[0].getsockname()[1]
    if mode == "down":
        server.close()
        await server.wait_closed()
    connector = proxy_connector(f"socks5h://127.0.0.1:{port}")
    # Windows reports a refused loopback connection only after about two seconds.
    timeout = aiohttp.ClientTimeout(sock_connect=0.5 if mode == "silent" else 10)
    try:
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            with pytest.raises(error) as raised:
                await session.get("http://twitch-socks.test/")
        assert isinstance(raised.value, (aiohttp.ClientConnectionError, TimeoutError))
    finally:
        server.close()


@pytest.mark.asyncio
async def test_untrusted_certificate_behind_socks_is_a_certificate_error():
    # HTTPClient.request and SessionTransport treat this as `tls` and do not retry it.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(Path(__file__).parent / "fixtures" / "helper-test-tls.pem")

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        _version, methods = await reader.readexactly(2)
        await reader.readexactly(methods)
        writer.write(b"\x05\x00")
        await reader.readexactly(4)
        await reader.readexactly((await reader.readexactly(1))[0] + 2)
        writer.write(b"\x05\x00\x00\x01" + bytes(6))
        await writer.drain()
        with contextlib.suppress(ssl.SSLError, ConnectionError):
            await writer.start_tls(context)
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        async with aiohttp.ClientSession(connector=proxy_connector(f"socks5h://127.0.0.1:{port}")) as session:
            with pytest.raises(aiohttp.ClientConnectorCertificateError):
                await session.get("https://twitch-socks.test/")
    finally:
        server.close()


@pytest.mark.asyncio
async def test_unusable_socks_setting_neither_raises_nor_piles_up_sessions():
    client = miner_client("socks5://proxy.test:1080")
    try:
        first = await client.get_session()
        client.settings.proxy = "socks5://:1080"
        second = await client.get_session()
        assert await client.get_session() is second
        assert client._retired_sessions == [first]
    finally:
        await client.close()


async def socks5_server(requested: list[str], target_port: int) -> asyncio.Server:
    """A no-auth SOCKS5 CONNECT server that records each destination and dials 127.0.0.1."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        _version, methods = await reader.readexactly(2)
        await reader.readexactly(methods)
        writer.write(b"\x05\x00")
        _version, _command, _reserved, kind = await reader.readexactly(4)
        if kind == 3:
            host = (await reader.readexactly((await reader.readexactly(1))[0])).decode()
        else:
            host = ".".join(str(part) for part in await reader.readexactly(4))
        port = struct.unpack("!H", await reader.readexactly(2))[0]
        requested.append(f"{host}:{port}")
        upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", target_port)
        writer.write(b"\x05\x00\x00\x01" + bytes(4) + bytes(2))

        async def pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            while data := await source.read(65536):
                sink.write(data)
                await sink.drain()
            sink.close()

        await asyncio.gather(pipe(reader, upstream_writer), pipe(upstream_reader, writer),
                             return_exceptions=True)

    return await asyncio.start_server(handle, "127.0.0.1", 0)


async def http_server() -> asyncio.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


def miner_client(proxy: str) -> HTTPClient:
    settings = SimpleNamespace(proxy=proxy, connection_quality=1)
    client = HTTPClient(settings, MagicMock(), MagicMock(), ClientType.WEB)  # type: ignore[arg-type]
    client._browser_mode = True  # never load or save the cookie file in tests
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["socks5", "socks5h"])
async def test_miner_session_sends_hostnames_through_a_live_socks5_proxy(scheme):
    requested: list[str] = []
    target = await http_server()
    target_port = target.sockets[0].getsockname()[1]
    proxy = await socks5_server(requested, target_port)
    client = miner_client(f"{scheme}://127.0.0.1:{proxy.sockets[0].getsockname()[1]}")
    try:
        session = await client.get_session()
        # .test never resolves locally, so a 200 proves the proxy resolved the name.
        async with session.get(f"http://twitch-socks.test:{target_port}/", proxy=request_proxy(
                client.settings.proxy)) as response:
            assert (response.status, await response.text()) == (200, "ok")
        assert requested == [f"twitch-socks.test:{target_port}"]
    finally:
        await client.close()
        proxy.close()
        target.close()


@pytest.mark.asyncio
async def test_miner_session_follows_socks_changes_and_keeps_cookies():
    client = miner_client("socks5://proxy.test:1080")
    first = await client.get_session()
    try:
        assert isinstance(first.connector, ProxyConnector)
        client.settings.proxy = "socks5://proxy.test:1080"
        assert await client.get_session() is first

        client.settings.proxy = "http://proxy.test:8080"
        second = await client.get_session()
        assert second is not first and not first.closed
        assert second.cookie_jar is first.cookie_jar
        assert not isinstance(second.connector, ProxyConnector)

        # Switching between HTTP proxies stays per request, without a new session.
        client.settings.proxy = "http://other.test:8080"
        assert await client.get_session() is second
        client.settings.proxy = ""
        assert await client.get_session() is second

        client.settings.proxy = "socks5h://other.test:1080"
        third = await client.get_session()
        assert third is not second and isinstance(third.connector, ProxyConnector)
    finally:
        await client.close()
    assert first.closed and second.closed and third.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(("setting", "sent"), [
    ("socks5://proxy.test:1080", None),
    ("http://proxy.test:8080", "http://proxy.test:8080"),
    ("", None),
])
async def test_miner_request_sends_proxy_only_for_http(setting, sent):
    client = miner_client(setting)
    response = SimpleNamespace(status=200, read=AsyncMock(return_value=b"{}"), release=MagicMock())
    session = SimpleNamespace(timeout=aiohttp.ClientTimeout(total=1), request=AsyncMock(return_value=response))
    client.get_session = AsyncMock(return_value=session)  # type: ignore[method-assign]
    client._twitch._state = None
    async with client.request("GET", "https://www.twitch.tv"):
        pass
    assert session.request.await_args.kwargs.get("proxy") == sent


@pytest.mark.asyncio
async def test_session_transport_rebuilds_for_socks_and_keeps_old_sessions_until_close(monkeypatch):
    created: list[MagicMock] = []

    def client_session(**kwargs):
        session = MagicMock(closed=False, kwargs=kwargs, close=AsyncMock())
        session.request.side_effect = aiohttp.ClientConnectionError()
        created.append(session)
        return session

    monkeypatch.setattr("src.auth.imported_session.aiohttp.ClientSession", client_session)
    setting = ["socks5h://proxy.test:1080"]
    transport = SessionTransport(lambda: setting[0])
    for value in ("socks5h://proxy.test:1080", "socks5h://proxy.test:1080", "http://proxy.test:8080", ""):
        setting[0] = value
        with pytest.raises(_TransientRequest):
            await transport.validate_token("test-token")

    assert len(created) == 2
    assert isinstance(created[0].kwargs["connector"], ProxyConnector)
    assert created[1].kwargs["connector"] is None
    assert [call.kwargs["proxy"] for session in created for call in session.request.call_args_list] == [
        None, None, "http://proxy.test:8080", None,
    ]
    created[0].close.assert_not_awaited()
    await transport.close()
    created[0].close.assert_awaited_once()
    created[1].close.assert_awaited_once()
    await created[0].kwargs["connector"].close()


@pytest.mark.asyncio
async def test_websocket_reads_the_proxy_and_session_on_each_attempt(monkeypatch):
    from src.websocket.websocket import Websocket

    settings = SimpleNamespace(proxy="socks5://proxy.test:1080")

    def connect(_url, *, proxy):
        if settings.proxy.startswith("socks5"):
            settings.proxy = "http://proxy.test:8080"
            raise aiohttp.ClientConnectionError()
        raise RuntimeError("Session is closed")

    session = SimpleNamespace(ws_connect=MagicMock(side_effect=connect))
    socket = Websocket.__new__(Websocket)
    socket._idx = 0
    socket._twitch = SimpleNamespace(settings=settings, get_session=AsyncMock(return_value=session))
    monkeypatch.setattr("src.websocket.websocket.asyncio.sleep", AsyncMock())
    async for _ in socket._backoff_connect("wss://example.invalid"):
        pass
    assert [call.kwargs["proxy"] for call in session.ws_connect.call_args_list] == [None, "http://proxy.test:8080"]
    assert socket._twitch.get_session.await_count == 2


@pytest.mark.asyncio
async def test_verify_proxy_tests_a_socks_setting_through_its_connector(monkeypatch):
    from src.web import app as web

    used = {}

    class Session:
        def __init__(self, **kwargs):
            used["connector"] = kwargs.get("connector")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            await used["connector"].close()

        def get(self, url, *, proxy, timeout):
            used["proxy"] = proxy
            raise aiohttp.ClientConnectionError()

    monkeypatch.setattr(web, "gui_manager", None)
    monkeypatch.setattr(web, "twitch_client", None)
    monkeypatch.setattr("aiohttp.ClientSession", Session)
    result = await web.verify_proxy(web.ProxyVerifyRequest(proxy="socks5h://proxy.test:1080"))
    assert result == {"success": False, "message": "Connection failed"}
    assert isinstance(used["connector"], ProxyConnector) and used["proxy"] is None


def test_socks_library_is_loaded_only_for_a_socks_proxy():
    code = (
        "import sys, src.core.client, src.web.gui_manager, src.web.app\n"
        "from src.utils import proxy_connector\n"
        "assert proxy_connector('http://proxy.test:8080') is None\n"
        "print('aiohttp_socks' in sys.modules)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                            cwd=Path(__file__).resolve().parents[1], check=True)
    assert result.stdout.split() == ["False"]
