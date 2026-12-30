"""Native login handoff: destination, admission, browser lifecycle and privacy."""

import asyncio
import json
import ssl
import stat
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web

from src.auth import login_helper
from src.auth.helper_errors import HelperDiagnostics
from src.auth.server_seed import SDKCookie, ServerSeed
from src.auth.session_bundle import SessionBundle, SessionError
from src.auth.session_diagnostics import SessionDiagnostic
from src.config import ClientType


def test_native_entrypoint_explains_direct_connection_without_export_files():
    result = subprocess.run(
        [sys.executable, "login_helper.py", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0
    assert "--tdm" in result.stdout
    assert "--output" not in result.stdout
    assert "--server-seed" not in result.stdout

CLOCK = 1000
CONNECTION = "A" * 43


def diagnostic(code, **context):
    return {"code": code, "stage": "issued_validation", "reason": "integrity",
            "operation": "Campaigns", "http_status": 599, "upstream_status": 200, **context}


def seed():
    return ServerSeed(SessionBundle.from_dict({
        "version": 1, "captured_at": 1000, "expires_at": 4600,
        "user_agent": "Test Chrome", "headers": {
            "authorization": "OAuth secret-test-auth", "client-integrity": "secret-integrity",
            "client-id": ClientType.WEB.CLIENT_ID, "x-device-id": "test-device",
        },
    }, now=CLOCK), SDKCookie("secret-sdk-cookie", 9000))


def connected():
    return {"version": 1, "connection": CONNECTION, "expires_at": 1600}


def accepted():
    return {"success": True, "session": {
        "state": "ready", "user_id": 123, "generation": 2, "expires_at": 4700,
    }, "allow_helper_connection": False}


def loopback_tls():
    # This deliberately untrusted, public fixture key is only used on loopback.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(Path(__file__).parent / "fixtures" / "helper-test-tls.pem")
    return context


@asynccontextmanager
async def instance(connect=None, complete=None, *, connect_status=200, complete_status=200, headers=None,
                   lose_ack=False, receipts=None, complete_text=None, receipt_status=200, receipt_text=None,
                   ssl_context=None):
    requests = []
    results = list(receipts or [accepted()])

    async def handler(request):
        body = await request.json() if request.can_read_body else None
        requests.append((request.path, dict(request.headers), body))
        if request.path.endswith("result"):
            if receipt_text is not None:
                return web.Response(text=receipt_text, status=receipt_status)
            value = results.pop(0) if len(results) > 1 else results[0]
            return web.json_response(value, status=receipt_status)
        if lose_ack and request.path.endswith("session"):
            request.transport.close()
            return web.Response()
        if complete_text is not None and request.path.endswith("session"):
            return web.Response(text=complete_text, status=complete_status)
        value = (connected() if connect is None else connect) if request.path.endswith("connect") else (accepted() if complete is None else complete)
        status = connect_status if request.path.endswith("connect") else complete_status
        return web.json_response(value, status=status, headers=headers)

    app = web.Application()
    app.router.add_post("/api/helper/connect", handler)
    app.router.add_post("/api/helper/session", handler)
    app.router.add_get("/api/helper/result", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ssl_context)
    await site.start()
    scheme = "https" if ssl_context else "http"
    address = f"{scheme}://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    try:
        yield address, requests
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("value", [
    "https://user:secret@example.test", "file:///private", "http://example.test/path",
    "http://example.test?token=secret", "http://example.test#secret", "http://example.test?",
    "http://example.test#", "ftp://example.test", "http://example.test\\@other.test",
    "http://example.test:99999", "http://example.test\n", "https://", "//example.test",
])
def test_destination_rejects_ambiguous_or_credential_bearing_input(value):
    with pytest.raises(SessionError, match="HELPER_DESTINATION") as error:
        login_helper.HelperDestination(value)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("value,expected", [
    ("http://192.168.1.2:8080/", "http://192.168.1.2:8080"),
    ("https://tdm.example.test", "https://tdm.example.test"),
    ("http://[::1]:8080/", "http://[::1]:8080"),
])
def test_explicit_lan_http_and_root_https_destinations_are_allowed(value, expected):
    assert login_helper.HelperDestination(value).url == expected


@pytest.mark.asyncio
async def test_protocol_uses_only_selected_instance_and_keeps_tickets_out_of_repr():
    async with instance(headers={"Set-Cookie": "ignored=server-secret"}) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            ticket = await client.connect()
            assert CONNECTION not in repr(ticket)
            assert await client.send(ticket, seed()) == 123
    assert [row[0] for row in requests] == ["/api/helper/connect", "/api/helper/session"]
    assert requests[0][2] == {}
    assert "Authorization" not in requests[0][1]
    assert requests[1][2] == seed().to_dict()
    assert requests[1][1]["Authorization"] == f"Bearer {CONNECTION}"
    assert all(row[1]["X-TDM-Request"] == "1" for row in requests)
    assert all("Cookie" not in row[1] for row in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("insecure", [False, True])
async def test_admission_redirect_never_connects_to_another_destination(insecure):
    async with instance() as (other, other_requests):
        # --insecure accepts only HTTPS on private addresses.
        async with instance(connect_status=307, headers={"Location": other + "/api/helper/connect"},
                            ssl_context=loopback_tls() if insecure else None) as (address, _requests):
            async with login_helper.HelperHTTP(login_helper.HelperDestination(address), insecure=insecure) as client:
                with pytest.raises(SessionError, match="HELPER_REDIRECT"):
                    await client.connect()
        assert other_requests == []


@pytest.mark.asyncio
async def test_native_cli_connects_with_only_url_and_no_terminal_input(tmp_path):
    async with instance(connect={"detail": "session_helper_disabled"}, connect_status=403) as (address, requests):
        result = await asyncio.to_thread(subprocess.run,
            [sys.executable, str(Path(__file__).resolve().parents[1] / "login_helper.py"),
             "--tdm", address, "--no-pause"],
            cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", timeout=15, check=False)
    assert result.returncode == 1
    assert "SESSION_HELPER_DISABLED" in result.stderr
    assert len(requests) == 1
    assert requests[0][0] == "/api/helper/connect"
    assert requests[0][2] == {}
    assert "Authorization" not in requests[0][1]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    {"version": True, "connection": CONNECTION, "expires_at": 1600},
    {"version": 2, "connection": CONNECTION, "expires_at": 1600},
    {"version": 1, "connection": "secret\nheader", "expires_at": 1600},
    {"version": 1, "connection": CONNECTION, "expires_at": 900},
    {"version": 1, "connection": CONNECTION, "expires_at": float("inf")},
    {"version": 1, "connection": CONNECTION, "expires_at": 999999},
    [], "private-error", {"version": 1},
])
async def test_admission_rejects_untrusted_or_expired_protocol(response):
    async with instance(connect=response) as (address, _requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError, match="HELPER_RESPONSE"):
                await client.connect()


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    {**accepted(), "success": False}, {**accepted(), "allow_helper_connection": True},
    {**accepted(), "session": {**accepted()["session"], "state": "validating"}},
    {**accepted(), "session": {**accepted()["session"], "expires_at": 900}},
    {**accepted(), "session": {**accepted()["session"], "user_id": True}},
    {**accepted(), "session": {**accepted()["session"], "generation": 0}},
    {"success": True}, [],
])
async def test_upload_never_reports_success_without_ready_renewed_server_state(response):
    async with instance(complete=response, receipts=[response]) as (address, _requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            with pytest.raises(SessionError, match="HELPER_RESULT_UNKNOWN"):
                await client.send(await client.connect(), seed())


@pytest.mark.asyncio
@pytest.mark.parametrize("insecure", [False, True])
async def test_redirect_cannot_receive_credentials(insecure):
    async with instance() as (other, other_requests):
        async with instance(complete_status=307, headers={"Location": other + "/api/helper/session"},
                            ssl_context=loopback_tls() if insecure else None) as (address, _requests):
            async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                                              insecure=insecure) as client:
                with pytest.raises(SessionError, match="HELPER_REDIRECT"):
                    await client.send(await client.connect(), seed())
        assert other_requests == []


@pytest.mark.asyncio
async def test_expired_admission_is_not_submitted():
    now = [CLOCK]
    async with instance() as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: now[0]) as client:
            ticket = await client.connect()
            now[0] = 1600
            with pytest.raises(SessionError, match="HELPER_EXPIRED"):
                await client.send(ticket, seed())
        assert len(requests) == 1


class FakeBrowser:
    address = "http://127.0.0.1:9222"

    def __init__(self, *, authentication_error=None):
        self.authentication_error = authentication_error
        self.entered = False
        self.closed = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def wait_authenticated(self, *, timeout):
        assert 0 < timeout <= 600
        if self.authentication_error:
            raise self.authentication_error


@pytest.mark.asyncio
@pytest.mark.parametrize("status,response,code", [
    (403, {"detail": "session_helper_disabled"}, "HELPER_DISABLED"),
    (401, {"detail": "session_helper_expired"}, "HELPER_EXPIRED"),
    (429, {"detail": "session_busy"}, "HELPER_BUSY"),
    (200, {"version": 1, "connection": "invalid", "expires_at": 1600}, "HELPER_RESPONSE"),
])
async def test_rejected_admission_does_not_launch_a_browser(status, response, code):
    browser = FakeBrowser()
    factory = Mock(return_value=browser)
    output = []
    async with instance(connect=response, connect_status=status) as (address, requests):
        helper = login_helper.NativeLoginHelper(address, browser_factory=factory, clock=lambda: CLOCK, report=output.append)
        with pytest.raises(SessionError, match=code):
            await helper.run()
        factory.assert_not_called()
        assert not browser.entered
        assert len(requests) == 1
        assert output == ["connecting"]


@pytest.mark.asyncio
async def test_handoff_closes_browser_before_reporting_success_and_never_writes_exports(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    browser = FakeBrowser()
    exporter = Mock(capture_seed=AsyncMock(return_value=seed()))
    output = []

    def report(key):
        if key == "success":
            assert browser.closed
        output.append(key)

    async with instance() as (address, requests):
        helper = login_helper.NativeLoginHelper(address, browser_factory=lambda: browser,
            exporter_factory=lambda _address, **kwargs: exporter, clock=lambda: CLOCK, report=report)
        await helper.run()
        assert browser.entered and browser.closed
        assert len(requests) == 2
        assert output[-1] == "success"
        assert list(tmp_path.rglob("*")) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [SessionError("CAPTURE_TIMEOUT"), asyncio.CancelledError()])
async def test_capture_failure_and_cancellation_close_browser_without_success_or_upload(error):
    browser = FakeBrowser()
    exporter = Mock(capture_seed=AsyncMock(side_effect=error))
    output = []
    async with instance() as (address, requests):
        helper = login_helper.NativeLoginHelper(address, browser_factory=lambda: browser,
            exporter_factory=lambda _address, **kwargs: exporter, clock=lambda: CLOCK, report=output.append)
        with pytest.raises(type(error)):
            await helper.run()
        assert browser.closed
        assert len(requests) == 1
        assert "success" not in output


@pytest.mark.asyncio
async def test_server_validation_failure_cleans_profile_and_redacts_response(capsys):
    browser = FakeBrowser()
    exporter = Mock(capture_seed=AsyncMock(return_value=seed()))
    output = []
    async with instance(complete={"detail": "secret-sdk-cookie"}, complete_status=400) as (address, _requests):
        helper = login_helper.NativeLoginHelper(address, browser_factory=lambda: browser,
            exporter_factory=lambda _address, **kwargs: exporter, clock=lambda: CLOCK, report=output.append)
        with pytest.raises(SessionError, match="HELPER_REJECTED") as error:
            await helper.run()
        assert browser.closed
        assert "secret" not in str(error.value)
        assert "success" not in output
        assert not capsys.readouterr().out


@pytest.mark.asyncio
async def test_native_browser_removes_owned_profile_after_launch_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(login_helper.tempfile, "tempdir", str(tmp_path))
    executable = tmp_path / "chrome"
    executable.touch()
    monkeypatch.setattr(login_helper.subprocess, "Popen", Mock(side_effect=OSError("private-details")))
    with pytest.raises(SessionError, match="HELPER_BROWSER"):
        async with login_helper.NativeChrome(executable=executable):
            pytest.fail("Browser launch must fail")
    assert list(tmp_path.iterdir()) == [executable]


@pytest.mark.asyncio
async def test_native_browser_arguments_cleanup_and_no_ordinary_profile_access(monkeypatch, tmp_path):
    monkeypatch.setattr(login_helper.tempfile, "tempdir", str(tmp_path))
    executable = tmp_path / "chrome"
    executable.touch()
    ordinary = tmp_path / "ordinary-profile"
    ordinary.mkdir()
    (ordinary / "Cookies").write_text("private-existing-state")
    process = Mock(pid=777, poll=Mock(return_value=None), wait=Mock(return_value=0))
    command = []

    def launch(arguments, **kwargs):
        command.extend(arguments)
        profile = Path(next(arg.split("=", 1)[1] for arg in arguments if arg.startswith("--user-data-dir=")))
        assert profile != ordinary
        (profile / "DevToolsActivePort").write_text("9222\n/devtools/browser/test-id\n")
        (profile / "Cookies").write_text("temporary-sensitive-state")
        assert kwargs["stderr"] == subprocess.DEVNULL
        return process

    monkeypatch.setattr(login_helper.subprocess, "Popen", launch)
    monkeypatch.setattr(login_helper.NativeChrome, "available_port", staticmethod(lambda: 9222))
    monkeypatch.setattr(login_helper.NativeChrome, "_wait_ready", AsyncMock())
    monkeypatch.setattr(login_helper.NativeChrome, "_request_close", AsyncMock())
    async with login_helper.NativeChrome(executable=executable) as browser:
        profile = browser.profile
        assert profile is not None and profile.exists()
        assert browser.address == ""
        assert "https://www.twitch.tv/login" in command
        assert not any(argument.startswith("--remote-debugging-") for argument in command)
        assert "--enable-automation" not in command
        assert "--headless" not in command
    assert not profile.exists()
    assert (ordinary / "Cookies").read_text() == "private-existing-state"
    process.wait.assert_called()


def test_invalid_destination_cli_error_does_not_echo_untrusted_url():
    result = subprocess.run([sys.executable, "login_helper.py", "--tdm", "https://user:secret@example.test"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 1
    assert "secret" not in result.stdout + result.stderr
    assert "HELPER_DESTINATION" in result.stdout + result.stderr


@pytest.mark.asyncio
async def test_native_browser_removes_auxiliary_temp_files_without_touching_parent_temp(monkeypatch, tmp_path):
    monkeypatch.setattr(login_helper.tempfile, "tempdir", str(tmp_path))
    shared = tmp_path / "system-temp"
    shared.mkdir()
    unrelated = shared / "unrelated"
    unrelated.write_text("preserve-existing-state")
    for name in ("TMPDIR", "TMP", "TEMP"):
        monkeypatch.setenv(name, str(shared))
    executable = tmp_path / "chrome"
    executable.touch()
    process = Mock(pid=777, poll=Mock(return_value=None), wait=Mock(return_value=0))
    auxiliary = []

    def launch(_arguments, **kwargs):
        for name in ("TMPDIR", "TMP", "TEMP"):
            artifact = Path(kwargs["env"][name]) / (".com.google.Chrome.test-" + name)
            artifact.write_text("temporary-browser-data")
            auxiliary.append(artifact)
        return process

    monkeypatch.setattr(login_helper.subprocess, "Popen", launch)
    monkeypatch.setattr(login_helper.NativeChrome, "_wait_ready", AsyncMock())
    monkeypatch.setattr(login_helper.NativeChrome, "_request_close", AsyncMock())
    async with login_helper.NativeChrome(executable=executable) as browser:
        profile = browser.profile
        assert all(path.exists() for path in auxiliary)
    assert all(not path.exists() for path in auxiliary)
    assert profile is not None and not profile.exists()
    assert unrelated.read_text() == "preserve-existing-state"
    assert list(shared.iterdir()) == [unrelated]
    assert all(login_helper.os.environ[name] == str(shared) for name in ("TMPDIR", "TMP", "TEMP"))


@pytest.mark.asyncio
async def test_lost_ack_recovers_receipt_without_reposting_credentials():
    async with instance(lose_ack=True, receipts=[{"state": "pending"}, accepted()]) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=3, receipt_interval=0) as client:
            assert await client.send(await client.connect(), seed()) == 123
    assert [row[0] for row in requests] == [
        "/api/helper/connect", "/api/helper/session", "/api/helper/result", "/api/helper/result"]
    assert requests[-1][2] is None
    assert requests[-1][1]["Authorization"] == f"Bearer {CONNECTION}"


@pytest.mark.asyncio
async def test_unconfirmed_lost_ack_reports_unknown_without_reopening_admission():
    async with instance(lose_ack=True, receipts=[{"state": "pending"}]) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            with pytest.raises(SessionError, match="HELPER_RESULT_UNKNOWN"):
                await client.send(await client.connect(), seed())
    assert len(requests) == 4
    assert [row[0] for row in requests].count("/api/helper/connect") == 1
    assert [row[0] for row in requests].count("/api/helper/session") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [
    "AUTH", "IDENTITY", "CATALOG", "ACCOUNT_MISMATCH", "REQUEST",
    "EXPIRED", "SDK_EXPIRED", "SDK_ISSUANCE", "SDK_TIMEOUT", "FORMAT",
    "REPLAY", "SDK_SEED", "SDK_COOKIE", "SDK_PAGE",
])
async def test_admission_preserves_known_validation_codes_without_reposting(code):
    async with instance(complete={"detail": "session_" + code.lower()}, complete_status=400) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
            assert error.value.code == code
    assert [row[0] for row in requests] == ["/api/helper/connect", "/api/helper/session"]


@pytest.mark.asyncio
@pytest.mark.parametrize("detail", ["session_private-secret", "session_auth\nprivate-secret", ["session_auth"], {"private-secret": 1}, None])
async def test_admission_never_echoes_unrecognized_remote_details(detail):
    async with instance(complete={"detail": detail}, complete_status=400) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
            assert error.value.code == "HELPER_REJECTED"
            assert "private-secret" not in str(error.value)
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_validation_detail_on_connect_remains_generic():
    async with instance(connect={"detail": "session_auth"}, connect_status=400) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError) as error:
                await client.connect()
            assert error.value.code == "HELPER_REJECTED"
    assert [row[0] for row in requests] == ["/api/helper/connect"]


@pytest.mark.asyncio
async def test_validation_detail_on_5xx_still_reconciles_without_reposting():
    async with instance(complete={"detail": "session_auth"}, complete_status=500,
                        receipts=[accepted()]) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            assert await client.send(await client.connect(), seed()) == 123
    assert [row[0] for row in requests] == [
        "/api/helper/connect", "/api/helper/session", "/api/helper/result"]


@pytest.mark.asyncio
async def test_server_browser_start_failure_is_reported_without_receipt_polling():
    async with instance(complete={"detail": "session_browser_start"}, complete_status=503,
                        receipts=[{"state": "pending"}]) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            with pytest.raises(SessionError, match="HELPER_SERVER_BROWSER"):
                await client.send(await client.connect(), seed())
    assert [row[0] for row in requests] == ["/api/helper/connect", "/api/helper/session"]


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows read-only deletion semantics")
async def test_native_cleanup_removes_readonly_files_only_in_owned_profile(tmp_path):
    profile = tmp_path / "owned"
    profile.mkdir()
    readonly = profile / "readonly-browser-file"
    readonly.write_text("temporary-browser-data")
    readonly.chmod(stat.S_IREAD)
    unrelated = tmp_path / "ordinary-profile-file"
    unrelated.write_text("preserve-existing-state")
    unrelated.chmod(stat.S_IREAD)
    browser = login_helper.NativeChrome()
    browser.profile = profile
    try:
        await browser.close()
        assert not profile.exists()
        assert browser.profile is None
        assert unrelated.read_text() == "preserve-existing-state"
        assert not unrelated.stat().st_mode & stat.S_IWRITE
    finally:
        for path in (readonly, unrelated):
            if path.exists():
                path.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.asyncio
async def test_cleanup_retries_when_a_child_disappears_but_profile_remains(monkeypatch, tmp_path):
    profile = tmp_path / "owned"
    profile.mkdir()
    (profile / "Cookies").write_text("temporary-browser-data")
    browser = login_helper.NativeChrome()
    browser.profile = profile
    remove = login_helper.shutil.rmtree
    attempts = []

    def raced_remove(path, **kwargs):
        attempts.append(path)
        if len(attempts) == 1:
            raise FileNotFoundError("browser already removed a temporary child")
        remove(path, **kwargs)

    monkeypatch.setattr(login_helper.shutil, "rmtree", raced_remove)
    await browser.close()
    assert not profile.exists()
    assert browser.profile is None
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_cleanup_outlasts_a_lock_that_a_killed_browser_releases_late(monkeypatch, tmp_path):
    profile = tmp_path / "owned"
    profile.mkdir()
    (profile / "Cookies").write_text("temporary-browser-data")
    browser = login_helper.NativeFirefox()
    browser.profile = profile
    remove = login_helper.shutil.rmtree
    attempts = []

    def locked_remove(path, **kwargs):
        attempts.append(path)
        if len(attempts) <= 6:  # still locked after 1.25 seconds
            raise PermissionError("a dying child process still holds a file")
        remove(path, **kwargs)

    monkeypatch.setattr(login_helper.shutil, "rmtree", locked_remove)
    delay = AsyncMock()
    monkeypatch.setattr(login_helper.asyncio, "sleep", delay)
    await browser.close()
    assert attempts == [profile] * 7
    assert delay.await_count == 6
    assert not profile.exists()
    assert browser.profile is None


@pytest.mark.asyncio
async def test_persistent_profile_lock_is_reported_without_claiming_cleanup(monkeypatch, tmp_path):
    profile = tmp_path / "owned"
    profile.mkdir()
    (profile / "Cookies").write_text("temporary-browser-data")
    browser = login_helper.NativeChrome()
    browser.profile = profile
    remove = Mock(side_effect=PermissionError("private-profile-path"))
    monkeypatch.setattr(login_helper.shutil, "rmtree", remove)
    delay = AsyncMock()
    monkeypatch.setattr(login_helper.asyncio, "sleep", delay)
    with pytest.raises(SessionError, match="HELPER_PROFILE_CLEANUP") as error:
        await browser.close()
    assert "private-profile-path" not in str(error.value)
    assert browser.profile == profile and profile.exists()
    assert remove.call_count == 40
    assert delay.await_count == 39
    assert all(call.args == (.25,) for call in delay.await_args_list)


@pytest.mark.asyncio
async def test_cleanup_does_not_follow_a_link_to_an_unrelated_readonly_file(tmp_path):
    profile = tmp_path / "owned"
    profile.mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.write_text("preserve-existing-state")
    unrelated.chmod(stat.S_IREAD)
    link = profile / "browser-link"
    browser = login_helper.NativeChrome()
    browser.profile = profile
    try:
        link.symlink_to(unrelated)
        await browser.close()
        assert not profile.exists()
        assert unrelated.read_text() == "preserve-existing-state"
        assert not unrelated.stat().st_mode & stat.S_IWRITE
    finally:
        unrelated.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.asyncio
async def test_login_wait_failure_closes_browser_and_does_not_capture():
    browser = FakeBrowser(authentication_error=SessionError("HELPER_LOGIN_TIMEOUT"))
    exporter = Mock()
    async with instance() as (address, requests):
        helper = login_helper.NativeLoginHelper(address, browser_factory=lambda: browser,
            exporter_factory=exporter, clock=lambda: CLOCK)
        with pytest.raises(SessionError, match="HELPER_LOGIN_TIMEOUT"):
            await helper.run()
    assert browser.closed
    exporter.assert_not_called()
    assert len(requests) == 1


def test_native_module_cli_does_not_expose_file_exports():
    result = subprocess.run([sys.executable, "-m", "src.auth.login_helper", "--help"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 0
    assert "--tdm" in result.stdout
    assert "--output" not in result.stdout


@pytest.mark.asyncio
async def test_protocol_accepts_a_json_reply_delivered_in_multiple_chunks(monkeypatch):
    import aiohttp

    first_read = asyncio.Event()
    original_read = aiohttp.StreamReader.read

    async def read(stream, count=-1):
        data = await original_read(stream, count)
        if data == b'{"version":1,':
            first_read.set()
        return data

    monkeypatch.setattr(aiohttp.StreamReader, "read", read)
    async def handler(request):
        await request.read()
        response = web.StreamResponse(headers={"Content-Type": "application/json"})
        await response.prepare(request)
        await response.write(b'{"version":1,')
        await first_read.wait()
        await response.write((f'"connection":"{CONNECTION}","expires_at":1600' + '}').encode())
        await response.write_eof()
        return response

    app = web.Application()
    app.router.add_post("/api/helper/connect", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        address = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            assert (await client.connect()).connection == CONNECTION
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_cleanup_removes_profile_even_if_owned_process_termination_errors(monkeypatch, tmp_path):
    profile = tmp_path / "owned"
    profile.mkdir()
    (profile / "Cookies").write_text("private-state")
    browser = login_helper.NativeChrome()
    browser.profile = profile
    browser.process = Mock(wait=Mock(side_effect=OSError("private-system-error")))
    monkeypatch.setattr(browser, "_request_close", AsyncMock())
    with pytest.raises(SessionError, match="HELPER_BROWSER_CLEANUP"):
        await browser.close()
    assert not profile.exists()


def test_frozen_chrome_launch_restores_external_library_environment(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/private/bundle", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/private/bundle:/system/original")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/system/original")
    monkeypatch.setenv("PATH", "/private/bundle/bin" + login_helper.os.pathsep + "/usr/bin")
    environment = login_helper.NativeChrome.external_environment()
    assert environment["LD_LIBRARY_PATH"] == "/system/original"
    assert environment["PATH"] == "/usr/bin"
    assert login_helper.os.environ["LD_LIBRARY_PATH"] == "/private/bundle:/system/original"


def test_unfrozen_chrome_launch_preserves_user_environment(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/user/libraries")
    assert login_helper.NativeChrome.external_environment()["LD_LIBRARY_PATH"] == "/user/libraries"


@pytest.mark.asyncio
async def test_native_browser_waits_for_twitch_authentication_without_exporting_cookie(monkeypatch):
    import json

    address = []
    commands = []

    async def version(request):
        return web.json_response({"webSocketDebuggerUrl": address[0].replace("http:", "ws:") + "/devtools/browser/test"})

    async def socket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            data = message.json()
            commands.append(data["method"])
            result = ({"processInfo": [{"type": "browser", "id": 123}]}
                      if data["method"] == "SystemInfo.getProcessInfo" else {"cookies": [
                          {"name": "auth-token", "domain": ".twitch.tv", "value": "secret-test-cookie"}]})
            await ws.send_json({"id": data["id"], "result": result})
        return ws

    app = web.Application()
    app.router.add_get("/json/version", version)
    app.router.add_get("/devtools/browser/test", socket)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    address.append(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}")
    browser = login_helper.NativeChrome()
    browser._capturing = True
    browser.address = address[0]
    browser.process = Mock(pid=123, poll=Mock(return_value=None))
    try:
        assert await browser.wait_authenticated(timeout=5) is None
        assert commands == ["SystemInfo.getProcessInfo", "Storage.getCookies"]
        assert "secret-test-cookie" not in json.dumps(browser.__dict__, default=str)
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_native_chrome_capture_uses_nonzero_debug_port(monkeypatch, tmp_path):
    monkeypatch.setattr(login_helper.tempfile, "tempdir", str(tmp_path))
    executable = tmp_path / "chrome"
    executable.touch()
    process = Mock(pid=123, poll=Mock(return_value=None), wait=Mock(return_value=0))
    arguments = []

    def launch(command, **kwargs):
        arguments.extend(command)
        # Legacy implementation waits for this file; the new one verifies its peer.
        profile = Path(next(a.split("=", 1)[1] for a in command if a.startswith("--user-data-dir=")))
        (profile / "DevToolsActivePort").write_text("9222\n/devtools/browser/test-id\n")
        return process

    monkeypatch.setattr(login_helper.subprocess, "Popen", launch)
    monkeypatch.setattr(login_helper.NativeChrome, "_wait_ready", AsyncMock(), raising=False)
    monkeypatch.setattr(login_helper.NativeChrome, "_request_close", AsyncMock())
    browser = login_helper.NativeChrome(executable=executable)
    browser._capturing = True
    async with browser:
        assert "--remote-debugging-port=0" not in arguments
        port = int(next(a.split("=", 1)[1] for a in arguments if a.startswith("--remote-debugging-port=")))
        assert 0 < port <= 65535


@pytest.mark.asyncio
@pytest.mark.parametrize("owned", [False, True])
async def test_browser_close_verifies_process_owner_before_sending_close(owned):
    address, commands = [], []

    async def version(request):
        return web.json_response({"webSocketDebuggerUrl": address[0].replace("http:", "ws:") + "/devtools/browser/peer"})

    async def socket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            data = message.json()
            commands.append(data["method"])
            result = {"processInfo": [{"type": "browser", "id": 123 if owned else 456}]}
            await ws.send_json({"id": data["id"], "result": result})
        return ws

    app = web.Application()
    app.router.add_get("/json/version", version)
    app.router.add_get("/devtools/browser/peer", socket)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    address.append(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}")
    browser = login_helper.NativeChrome()
    browser.address = address[0]
    browser.process = Mock(pid=123)
    try:
        if owned:
            await browser._request_close()
            assert commands == ["SystemInfo.getProcessInfo", "Browser.close"]
        else:
            with pytest.raises(SessionError, match="HELPER_BROWSER_OWNER"):
                await browser._request_close()
            assert commands == ["SystemInfo.getProcessInfo"]
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,text", [
    (504, "<html>gateway timeout</html>"), (200, '{"success":'), (200, '{}'),
    (503, '{"detail":"private-unrecognized-error"}'), (503, '{"detail":'),
    (500, '{"detail":"session_browser_start"}'),
])
async def test_ambiguous_upload_response_recovers_committed_receipt(status, text):
    async with instance(complete_status=status, complete_text=text, receipts=[{"state": "pending"}, accepted()]) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=3, receipt_interval=0) as client:
            assert await client.send(await client.connect(), seed()) == 123
    assert [row[0] for row in requests] == ["/api/helper/connect", "/api/helper/session", "/api/helper/result", "/api/helper/result"]


@pytest.mark.asyncio
async def test_cancellation_during_close_waits_for_owned_process_and_profile_cleanup(monkeypatch, tmp_path):
    profile = tmp_path / "owned"
    profile.mkdir()
    (profile / "Cookies").write_text("private-state")
    browser = login_helper.NativeChrome()
    browser.profile = profile
    process = Mock(pid=123, wait=Mock(return_value=0))
    browser.process = process
    entered, release = asyncio.Event(), asyncio.Event()

    async def request_close():
        entered.set()
        await release.wait()

    monkeypatch.setattr(browser, "_request_close", request_close)
    closing = asyncio.create_task(browser.close())
    await entered.wait()
    closing.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    process.wait.assert_called()
    assert browser.process is None
    assert not profile.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX terminal signals")
@pytest.mark.parametrize("signal_name", ["SIGTERM", "SIGHUP"])
def test_cli_termination_drains_cleanup_before_exit(tmp_path, signal_name):
    import os
    import signal
    import time

    ready, cleaned = tmp_path / "ready", tmp_path / "cleaned"
    program = '''
import asyncio
from pathlib import Path
from src.auth.login_helper import LoginHelperCLI
class Helper:
    async def run(self):
        Path(READY).touch()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            Path(CLEANED).touch()
try:
    asyncio.run(LoginHelperCLI.run_cancellable(Helper()))
except asyncio.CancelledError:
    raise SystemExit(130)
'''.replace("READY", repr(str(ready))).replace("CLEANED", repr(str(cleaned)))
    child = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists(), child.communicate(timeout=1)[1]
        os.kill(child.pid, getattr(signal, signal_name))
        assert child.wait(timeout=5) == 130
        assert cleaned.exists()
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", sorted(HelperDiagnostics.SERVER_CODES - SessionDiagnostic.HTTP_STATUSES.keys()))
async def test_all_fixed_server_upload_codes_have_guidance_and_no_repost(code):
    async with instance(complete={"detail": "session_" + code.lower()}, complete_status=400) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    assert error.value.code == code
    assert error.value.diagnostic.stage == "session_upload"
    assert error.value.diagnostic.http_status == 400
    assert code in HelperDiagnostics.KEYS
    assert [row[0] for row in requests] == ["/api/helper/connect", "/api/helper/session"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status,server_code,client_code", [
    (400, "CATALOG", "CATALOG"), (403, "HELPER_DISABLED", "HELPER_DISABLED"),
    (401, "CONNECTION", "HELPER_EXPIRED"), (429, "BUSY", "HELPER_BUSY"),
    (400, "STALE", "STALE"), (503, "BROWSER_START", "HELPER_SERVER_BROWSER"),
])
async def test_matching_server_diagnostic_preserves_safe_context_and_actual_http_status(status, server_code, client_code):
    response = {"detail": "session_" + server_code.lower(), "diagnostic": diagnostic(server_code),
                "private-response": "secret-cookie"}
    async with instance(complete=response, complete_status=status) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    result = error.value.diagnostic.to_dict()
    assert result == {**diagnostic(client_code), "http_status": status}
    assert "secret-cookie" not in str(error.value) + json.dumps(result)
    assert len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("untrusted", [None, [], "secret-cookie", {"code": "AUTH"}, {"code": "CATALOG\nsecret-cookie"}])
async def test_mismatching_or_malformed_diagnostic_never_relabels_server_rejection(untrusted):
    async with instance(complete={"detail": "session_catalog", "diagnostic": untrusted}, complete_status=400) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    assert error.value.code == "HELPER_REJECTED"
    assert error.value.diagnostic.stage == "session_upload"
    assert error.value.diagnostic.http_status == 400
    assert "secret-cookie" not in str(error.value) + json.dumps(error.value.diagnostic.to_dict())
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_matching_diagnostic_drops_arbitrary_context_values():
    response = {"detail": "session_catalog", "diagnostic": diagnostic(
        "CATALOG", stage="secret-profile", reason="secret-token", operation="private-account",
        upstream_status=True, response="secret-response", headers={"authorization": "secret-cookie"},
    )}
    async with instance(complete=response, complete_status=400) as (address, _requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    result = error.value.diagnostic.to_dict()
    assert result == {"code": "CATALOG", "stage": "session_upload", "reason": "http_error",
                      "operation": "unknown", "http_status": 400, "upstream_status": None}
    assert "secret" not in str(error.value) + json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(400, "CATALOG"), (400, "SAVE"), (503, "STOPPED")])
async def test_receipt_reports_fixed_definitive_server_failure_without_reupload(status, code):
    response = {"detail": "session_" + code.lower(), "diagnostic": diagnostic(code)}
    async with instance(complete_text="gateway secret-cookie", complete_status=502,
                        receipts=[response], receipt_status=status) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    assert error.value.code == code
    assert error.value.diagnostic.stage == "issued_validation"
    assert error.value.diagnostic.http_status == status
    assert [row[0] for row in requests] == ["/api/helper/connect", "/api/helper/session", "/api/helper/result"]
    assert "secret-cookie" not in str(error.value) + json.dumps(error.value.diagnostic.to_dict())


@pytest.mark.asyncio
@pytest.mark.parametrize("status,detail", [(401, "session_connection"), (403, "session_helper_disabled"),
                                           (429, "session_busy"), (400, "private-response"),
                                           (503, "session_helper_failed"), (400, "session_delivery"),
                                           (503, "session_unavailable"), (401, "session_catalog"),
                                           (503, "session_catalog")])
async def test_unavailable_receipt_is_unknown_and_keeps_last_safe_http_context(status, detail):
    async with instance(complete_status=502, complete_text="private-response",
                        receipts=[{"detail": detail}], receipt_status=status) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    assert error.value.code == "HELPER_RESULT_UNKNOWN"
    assert error.value.diagnostic.stage == "helper_receipt"
    assert error.value.diagnostic.http_status == status
    assert "private-response" not in str(error.value) + json.dumps(error.value.diagnostic.to_dict())
    assert [row[0] for row in requests].count("/api/helper/session") == 1
    assert [row[0] for row in requests].count("/api/helper/result") == 2


@pytest.mark.asyncio
async def test_pending_receipt_retains_ambiguous_upload_diagnostic_without_claiming_failure():
    response = {"detail": "session_helper_failed", "diagnostic": diagnostic(
        "HELPER_FAILED", stage="server_issuance", reason="unexpected_exception", operation="unknown", upstream_status=None)}
    async with instance(complete=response, complete_status=503, receipts=[{"state": "pending"}]) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    assert error.value.code == "HELPER_RESULT_UNKNOWN"
    assert error.value.diagnostic.stage == "server_issuance"
    assert error.value.diagnostic.reason == "unexpected_exception"
    assert error.value.diagnostic.http_status == 503
    assert [row[0] for row in requests].count("/api/helper/session") == 1


@pytest.mark.asyncio
async def test_malformed_receipt_preserves_last_safe_parse_failure():
    async with instance(lose_ack=True, receipt_status=502, receipt_text="secret-cookie") as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    assert error.value.code == "HELPER_RESULT_UNKNOWN"
    assert error.value.diagnostic.stage == "helper_receipt"
    assert error.value.diagnostic.reason == "invalid_json"
    assert error.value.diagnostic.http_status == 502
    assert [row[0] for row in requests].count("/api/helper/session") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["browser_start", "browser_login", "browser_capture", "browser_cleanup"])
async def test_unexpected_local_exception_identifies_phase_without_private_text(phase):
    failure = RuntimeError("private-cookie secret-profile")

    class Browser(FakeBrowser):
        async def __aenter__(self):
            if phase == "browser_start":
                raise failure
            return await super().__aenter__()

        async def __aexit__(self, *args):
            await super().__aexit__(*args)
            if phase == "browser_cleanup":
                raise failure

    browser = Browser(authentication_error=failure if phase == "browser_login" else None)
    exporter = Mock(capture_seed=AsyncMock(side_effect=failure if phase == "browser_capture" else None,
                                         return_value=seed()))
    async with instance() as (address, requests):
        helper = login_helper.NativeLoginHelper(address, browser_factory=lambda: browser,
            exporter_factory=lambda _address, **kwargs: exporter, clock=lambda: CLOCK)
        with pytest.raises(SessionError) as error:
            await helper.run()
    assert error.value.code == "HELPER_FAILED"
    assert error.value.diagnostic.stage == phase
    assert error.value.diagnostic.reason == "unexpected_exception"
    assert "private-cookie" not in str(error.value) + json.dumps(error.value.diagnostic.to_dict())
    if phase != "browser_start":
        assert browser.closed
    assert len(requests) == (2 if phase == "browser_cleanup" else 1)


@pytest.mark.asyncio
async def test_known_capture_failure_keeps_phase_during_browser_cleanup():
    browser = FakeBrowser()
    exporter = Mock(capture_seed=AsyncMock(side_effect=SessionError("CAPTURE_TIMEOUT")))
    async with instance() as (address, requests):
        helper = login_helper.NativeLoginHelper(address, browser_factory=lambda: browser,
            exporter_factory=lambda _address, **kwargs: exporter, clock=lambda: CLOCK)
        with pytest.raises(SessionError) as error:
            await helper.run()
    assert error.value.code == "CAPTURE_TIMEOUT"
    assert error.value.diagnostic.stage == "browser_capture"
    assert error.value.diagnostic.reason == "timeout"
    assert browser.closed and len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,reason", [
    (login_helper.aiohttp.ClientSSLError(None, OSError("secret-tls")), "tls"),
    (login_helper.aiohttp.ClientConnectorDNSError(None, OSError("secret-host")), "dns"),
    (TimeoutError("secret-endpoint"), "timeout"),
    (OSError("secret-address"), "connection"),
])
async def test_helper_transport_failure_has_safe_reason_without_exception_text(failure, reason):
    class Request:
        async def __aenter__(self):
            raise failure

        async def __aexit__(self, *args):
            pass

    client = login_helper.HelperHTTP(login_helper.HelperDestination("http://localhost:8080"))
    client.http = SimpleNamespace(request=lambda *args, **kwargs: Request())
    with pytest.raises(SessionError) as error:
        await client.connect()
    assert error.value.code == "HELPER_NETWORK"
    assert error.value.diagnostic.stage == "helper_connect"
    assert error.value.diagnostic.reason == reason
    assert error.value.diagnostic.http_status is None
    assert "secret" not in str(error.value) + json.dumps(error.value.diagnostic.to_dict())


@pytest.mark.asyncio
async def test_response_limit_is_distinct_from_server_rejection():
    async with instance(connect={"private-value": "secret-cookie" * 10000}) as (address, _requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address)) as client:
            with pytest.raises(SessionError) as error:
                await client.connect()
    assert error.value.code == "HELPER_RESPONSE"
    assert error.value.diagnostic.stage == "helper_connect"
    assert error.value.diagnostic.reason == "response_limit"
    assert error.value.diagnostic.http_status == 200
    assert "secret-cookie" not in str(error.value) + json.dumps(error.value.diagnostic.to_dict())


@pytest.mark.asyncio
async def test_malformed_upload_error_keeps_status_and_parse_reason_without_receipt_replay():
    async with instance(complete_text="secret-cookie", complete_status=400) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    assert error.value.code == "HELPER_REJECTED"
    assert error.value.diagnostic.stage == "session_upload"
    assert error.value.diagnostic.reason == "invalid_json"
    assert error.value.diagnostic.http_status == 400
    assert [row[0] for row in requests] == ["/api/helper/connect", "/api/helper/session"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status,detail,expected", [(503, "session_unavailable", "UNAVAILABLE"),
                                                    (503, "session_stopped", "STOPPED"),
                                                    (503, "session_helper_failed", "HELPER_FAILED"),
                                                    (400, "session_format", "FORMAT")])
async def test_connect_preserves_fixed_admission_errors_before_credentials(status, detail, expected):
    async with instance(connect={"detail": detail}, connect_status=status) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address)) as client:
            with pytest.raises(SessionError) as error:
                await client.connect()
    assert error.value.code == expected
    assert error.value.diagnostic.stage == "helper_connect"
    assert error.value.diagnostic.http_status == status
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_mismatched_receipt_diagnostic_remains_unknown_instead_of_definitive():
    async with instance(complete_status=502, complete_text="secret-response",
                        receipts=[{"detail": "session_catalog", "diagnostic": diagnostic("AUTH")}],
                        receipt_status=400) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK,
                receipt_attempts=2, receipt_interval=0) as client:
            with pytest.raises(SessionError) as error:
                await client.send(await client.connect(), seed())
    assert error.value.code == "HELPER_RESULT_UNKNOWN"
    assert error.value.diagnostic.stage == "helper_receipt"
    assert error.value.diagnostic.reason == "http_error"
    assert error.value.diagnostic.http_status == 400
    assert [row[0] for row in requests].count("/api/helper/session") == 1


@pytest.mark.asyncio
async def test_wrong_status_validation_diagnostic_keeps_upload_ambiguous():
    response = {"detail": "session_catalog", "diagnostic": diagnostic("CATALOG")}
    async with instance(complete=response, complete_status=503, receipts=[accepted()]) as (address, requests):
        async with login_helper.HelperHTTP(login_helper.HelperDestination(address), clock=lambda: CLOCK) as client:
            assert await client.send(await client.connect(), seed()) == 123
    assert [row[0] for row in requests] == ["/api/helper/connect", "/api/helper/session", "/api/helper/result"]
