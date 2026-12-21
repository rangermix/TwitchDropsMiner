"""Issue browser SDK proof on the server using a narrowly scoped private seed."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass, field
from ipaddress import IPv6Address
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol

from yarl import URL

from src.auth.browser_session import BrowserSession
from src.auth.imported_session import SessionTransport
from src.auth.server_seed import SDKCookie, ServerSeed
from src.auth.session_bundle import PrivateSessionFile, SessionBundle, SessionError
from src.auth.session_helper import BrowserExporter, CaptureProtocol, DevToolsPipe
from src.auth.session_renewal import RenewalConnection, RenewalLoop, RenewalSender
from src.config import ClientType
from src.i18n import _
from src.utils.proxy import SOCKS_SCHEMES


if TYPE_CHECKING:
    from src.diagnostics import Diagnostics


class BrowserTargets(Protocol):
    def target(self, *, extra_events: frozenset[str] = frozenset()) -> AbstractAsyncContextManager[CaptureProtocol]: ...


class BrowserOwner(Protocol):
    def start(self, *, proxy: BrowserProxy | None = None) -> AbstractAsyncContextManager[BrowserTargets]: ...


@dataclass(frozen=True)
class SDKBootstrap:
    """Identity-validated OAuth input, with no invented proof or expiry."""

    headers: Mapping[str, str] = field(repr=False)

    @classmethod
    def from_token(cls, token: str) -> SDKBootstrap:
        if not SessionBundle.valid_token(token):
            raise SessionError("FORMAT")
        return cls(MappingProxyType({"authorization": f"OAuth {token}",
            "client-id": ClientType.WEB.CLIENT_ID, "x-device-id": secrets.token_hex(16),
            "client-session-id": secrets.token_hex(16)}))


@dataclass(frozen=True)
class BrowserProxy:
    """One browser proxy endpoint with credentials kept out of launch arguments."""

    origin: str
    username: str | None = field(repr=False)
    password: str = field(repr=False)

    @classmethod
    def from_setting(cls, value: str | None) -> BrowserProxy | None:
        if not value:
            return None
        try:
            if any(char.isspace() or char in "\\?#" or ord(char) < 32 for char in value):
                raise ValueError
            url = URL(value)
            host, port = url.raw_host, url.port
            socks = url.scheme in SOCKS_SCHEMES
            if (url.scheme not in ("http", "https", *SOCKS_SCHEMES) or not host or port is None
                    or not 1 <= port <= 65535 or url.raw_path != "/"
                    or url.raw_authority.endswith(":")):
                raise ValueError
            if socks and (url.user is not None or url.password is not None):
                # Chromium cannot authenticate to a SOCKS proxy.
                raise ValueError
            if ":" in host:
                # Reject scoped IPv6, which has different proxy URL handling.
                if "%" in host:
                    raise ValueError
                IPv6Address(host)
            elif not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?", host):
                # Chromium's flag accepts proxy lists and a direct:// fallback.
                raise ValueError
            # Chromium's SOCKS5 already resolves hostnames at the proxy, as socks5h asks.
            origin = url.origin().with_scheme("socks5") if socks else url.origin()
            return cls(str(origin), url.user, url.password or "")
        except (ValueError, UnicodeError):
            raise SessionError("CONFIG", reason="proxy") from None


class OwnedChromium:
    """Own a temporary profile and process group; never attach to a user's browser."""

    # Chromium reads commands on fd 3 and writes replies on fd 4. subprocess keeps
    # inherited descriptor numbers, so remap immediately before Chromium, after
    # any display wrapper. The entire process group remains owned by this class.
    LAUNCHER = (
        "import fcntl,os,sys\n"
        "fds=[int(fd) for fd in sys.argv[1:3]]\n"
        "high=[fcntl.fcntl(fd,fcntl.F_DUPFD,5) for fd in fds]\n"
        "[os.dup2(fd,target) for fd,target in zip(high,(3,4))]\n"
        "[os.close(fd) for fd in {*fds,*high}-{3,4}]\n"
        "os.execvp(sys.argv[3],sys.argv[3:])\n"
    )

    def __init__(self, executable: str, *, no_sandbox: bool = False, startup_timeout: float = 20):
        self.executable, self.no_sandbox = executable, no_sandbox
        self.startup_timeout = startup_timeout
        # Whether the last Linux start lacked xvfb-run; Twitch can reject headless proofs.
        self.headless_fallback = False

    async def wait_ready(self, process: asyncio.subprocess.Process, profile: Path) -> str:
        async with asyncio.timeout(self.startup_timeout):  # type: ignore[attr-defined]
            while process.returncode is None:
                try:
                    lines = (profile / "DevToolsActivePort").read_text().splitlines()
                except FileNotFoundError:
                    await asyncio.sleep(.05)
                    continue
                if (len(lines) != 2 or not lines[0].isdecimal() or not 0 < int(lines[0]) < 65536
                        or not re.fullmatch(r"/devtools/browser/[a-zA-Z0-9-]+", lines[1])):
                    raise SessionError("BROWSER_START")
                return f"http://127.0.0.1:{int(lines[0])}"
        raise SessionError("BROWSER_START")

    @staticmethod
    async def stop(process: asyncio.subprocess.Process) -> None:
        def send(*, force: bool = False) -> None:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
                elif process.returncode is None:
                    process.kill() if force else process.terminate()

        send()
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            pass
        finally:
            # The leader can exit before descendants that ignore SIGTERM.
            send(force=True)
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), 2)
            except TimeoutError:
                raise SessionError("BROWSER_STOP") from None

    @classmethod
    async def finish_stop(cls, process: asyncio.subprocess.Process) -> None:
        cleanup = asyncio.create_task(cls.stop(process))
        interrupted = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                interrupted = True
        cleanup.result()
        if interrupted:
            raise asyncio.CancelledError

    async def wait_pipe(self, pipe: DevToolsPipe) -> None:
        await pipe.browser.command("Browser.getVersion", timeout=self.startup_timeout)

    @asynccontextmanager
    async def process(self, args: list[str], profile: Path, **options: Any) -> AsyncIterator[asyncio.subprocess.Process]:
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                start_new_session=os.name == "posix",
                env={**os.environ, "XDG_CONFIG_HOME": str(profile / "config"),
                     "XDG_CACHE_HOME": str(profile / "cache")},
                **options,
            )
            yield process
        except OSError:
            raise SessionError("BROWSER_START") from None
        finally:
            if process is not None:
                await self.finish_stop(process)

    @asynccontextmanager
    async def start(self, *, proxy: BrowserProxy | None = None) -> AsyncIterator[BrowserTargets]:
        with tempfile.TemporaryDirectory(prefix="tdm-renew-") as directory:
            profile = Path(directory)
            args = [
                self.executable, f"--user-data-dir={profile}",
                # pass_fds is POSIX-only; Windows keeps the owned loopback port.
                *(["--remote-debugging-pipe"] if os.name == "posix" else
                  ["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0"]),
                "--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled", "about:blank",
            ]
            if self.no_sandbox:
                args.insert(1, "--no-sandbox")
            if proxy is not None:
                args.append(f"--proxy-server={proxy.origin}")
            display_runner = shutil.which("xvfb-run") if os.name == "posix" else None
            display_args: list[str] = []
            # macOS Chromium never uses X, so only Linux is told to install xvfb.
            self.headless_fallback = os.name == "posix" and sys.platform.startswith("linux") and not display_runner
            if self.headless_fallback:
                logging.getLogger("TwitchDrops").warning(_.t["login"]["headless_renewal"])
            if display_runner:
                # Keep SDK issuance in a normal browser, matching interactive login.
                # Keep Xauthority in the owned profile so forced cleanup removes it too.
                # Never share the interactive VNC display.
                args.append("--window-size=1200,760")
                display_args = [display_runner, "-a", "-f", str(profile / "Xauthority"),
                                "-s", "-screen 0 1280x800x24 -nolisten tcp"]
            else:
                args.insert(1, "--headless=new")
            if os.name != "posix":
                async with self.process(args, profile) as process:
                    try:
                        address = await self.wait_ready(process, profile)
                    except (OSError, ValueError, TimeoutError):
                        raise SessionError("BROWSER_START") from None
                    yield BrowserExporter(address)
                return
            child_in, parent_out = os.pipe()
            parent_in, child_out = os.pipe()
            owned = [child_in, child_out, parent_in, parent_out]
            try:
                forwarded: list[int] = []
                if display_runner:
                    import fcntl

                    # xvfb-run can overwrite/close fd 3. Carry both pipe ends above
                    # wrapper-reserved descriptors until the final exec launcher.
                    for fd in (child_in, child_out):
                        try:
                            duplicate = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 64)
                        except OSError:
                            raise SessionError("BROWSER_START") from None
                        owned.append(duplicate)
                        forwarded.append(duplicate)
                child_fds = tuple(forwarded) if forwarded else (child_in, child_out)
                launcher = [sys.executable, "-I", "-S", "-c", self.LAUNCHER, *map(str, child_fds)]
                async with self.process([*display_args, *launcher, *args], profile, pass_fds=child_fds):
                    for fd in (child_in, child_out, *forwarded):
                        os.close(fd)
                        owned.remove(fd)
                    owned = []  # DevToolsPipe.open owns the parent ends from here.
                    async with DevToolsPipe.open(parent_out, parent_in) as pipe:
                        try:
                            await self.wait_pipe(pipe)
                        except (SessionError, TimeoutError):
                            raise SessionError("BROWSER_START") from None
                        yield pipe
            finally:
                for fd in owned:
                    os.close(fd)


class SDKExchange:
    """Correlate a POST issuance with its uncached network response."""

    URL = "https://gql.twitch.tv/integrity"

    def __init__(self, diagnostics: Diagnostics | None = None, *, proxy: BrowserProxy | None = None):
        self.diagnostics = diagnostics
        self.proxy_auth = proxy if proxy is not None and proxy.username is not None else None
        self.proxy_attempts: set[str] = set()
        self.posts: set[str] = set()
        self.responses: dict[str, dict[str, Any]] = {}
        self.cached: set[str] = set()
        self.loaded = asyncio.Event()
        self.proof: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    async def respond_to_auth(self, protocol: CaptureProtocol, params: dict[str, Any]) -> None:
        request_id = params["requestId"]
        challenge = params["authChallenge"]
        response = {"response": "CancelAuth"}
        proxy = self.proxy_auth
        if (proxy is not None and proxy.username is not None
                and challenge.get("source") == "Proxy" and challenge.get("origin") == proxy.origin
                and challenge.get("scheme", "").lower() == "basic"
                and request_id not in self.proxy_attempts and len(self.proxy_attempts) < 16):
            self.proxy_attempts.add(request_id)
            response = {"response": "ProvideCredentials", "username": proxy.username, "password": proxy.password}
        await protocol.command("Fetch.continueWithAuth", {
            "requestId": request_id, "authChallengeResponse": response,
        })

    async def run(self, protocol: CaptureProtocol) -> None:
        while True:
            event = await protocol.events.get()
            if event is None:
                raise SessionError("BROWSER_PROTOCOL")
            method, params = event["method"], event["params"]
            request_id = params.get("requestId")
            if len(self.posts) + len(self.responses) + len(self.cached) > 256:
                raise SessionError("CAPTURE_LIMIT")
            if method == "Fetch.authRequired":
                await self.respond_to_auth(protocol, params)
            elif method == "Fetch.requestPaused":
                request = params["request"]
                if (request.get("url") != BrowserSession.PAGE or request.get("method") != "GET"
                        or params.get("resourceType") != "Document"):
                    if self.proxy_auth is None:
                        raise SessionError("SDK_PAGE")
                    await protocol.command("Fetch.continueRequest", {"requestId": request_id})
                    continue
                await protocol.command("Fetch.fulfillRequest", {
                    "requestId": request_id, "responseCode": 200,
                    "responseHeaders": [{"name": "Content-Type", "value": "text/html; charset=utf-8"}],
                    "body": base64.b64encode(b"<!doctype html><html><body></body></html>").decode(),
                })
            elif method == "Page.loadEventFired":
                self.loaded.set()
            elif method == "Network.requestWillBeSent":
                request = params["request"]
                if request.get("url") == self.URL and request.get("method") == "POST":
                    self.posts.add(request_id)
            elif method == "Network.requestServedFromCache":
                self.cached.add(request_id)
            elif method == "Network.responseReceived" and request_id in self.posts:
                self.responses[request_id] = params["response"]
                if self.diagnostics is not None and params["response"].get("status") != 200:
                    self.diagnostics.record("twitch_integrity", status=params["response"].get("status"))
            elif method == "Network.loadingFailed" and request_id in self.posts:
                if self.diagnostics is not None:
                    self.diagnostics.record("twitch_integrity", outcome="connection")
                raise SessionError("SDK_ISSUANCE")
            elif method == "Network.loadingFinished" and request_id in self.posts:
                response = self.responses.get(request_id, {})
                if (response.get("url") != self.URL or response.get("status") != 200
                        or response.get("fromDiskCache") or response.get("fromServiceWorker")
                        or request_id in self.cached):
                    if self.diagnostics is not None and response.get("status") == 200:
                        self.diagnostics.record("twitch_integrity", {"error": "SDK_ISSUANCE"}, status=200)
                    raise SessionError("SDK_ISSUANCE")
                try:
                    data = await protocol.body(request_id)
                except SessionError as error:
                    if self.diagnostics is not None:
                        self.diagnostics.record("twitch_integrity", {"error": error.code}, status=200, outcome="decode")
                    raise
                if self.diagnostics is not None:
                    self.diagnostics.record("twitch_integrity", data, status=200)
                if not self.proof.done():
                    self.proof.set_result(data)


class SDKAcquisition:
    """Shared network proof for server renewal and isolated native bootstrap."""

    EVENTS = frozenset({
        "Fetch.requestPaused", "Page.loadEventFired",
        "Network.requestServedFromCache", "Network.loadingFailed",
    })
    SDK_URL = (
        "https://k.twitchcdn.net/149e9513-01fa-4fb0-aad4-566afd725d1b/"
        "2d206a39-8ed7-437e-a3be-862e0f06eea3/p.js"
    )
    SCRIPT = """async function(headers, sdk) {
      return await new Promise(resolve => {
        const deadline = setTimeout(() => resolve({failure: 'sdk_timeout'}), 90000);
        const finish = value => { clearTimeout(deadline); resolve(value); };
        document.addEventListener('kpsdk-load', () => window.KPSDK.configure([
          {protocol: 'https:', method: 'POST', domain: 'gql.twitch.tv', path: '/integrity'}
        ]), {once: true});
        document.addEventListener('kpsdk-ready', async () => {
          try {
            const r = await window.fetch('https://gql.twitch.tv/integrity', {
              method: 'POST', headers, body: null, credentials: 'omit', mode: 'cors',
              signal: AbortSignal.timeout(30000)
            });
            finish({status: r.status, data: await r.json()});
          } catch (_) { finish({failure: 'issuance_fetch'}); }
        }, {once: true});
        const script = document.createElement('script');
        script.onerror = () => finish({failure: 'sdk_script'});
        script.src = sdk;
        document.body.appendChild(script);
      });
    }"""

    def __init__(self, *, clock: Callable[[], float] = time.time, timeout: float = 120,
                 diagnostics: Diagnostics | None = None):
        self.clock, self.timeout = clock, timeout
        self.diagnostics = diagnostics

    @staticmethod
    def issuance_headers(bundle: SessionBundle | SDKBootstrap) -> dict[str, str]:
        """Use the integrity endpoint's contract rather than GraphQL-only headers."""
        return {
            **{key: bundle.headers[key] for key in (
                "authorization", "client-id", "client-session-id", "client-version",
            ) if key in bundle.headers},
            "x-device-id": bundle.headers.get("x-device-id") or bundle.headers["device-id"],
            "client-request-id": secrets.token_hex(16),
        }

    async def run(self, protocol: CaptureProtocol, bundle: SessionBundle | SDKBootstrap,
                  cookie: SDKCookie | None = None, *, initial: bool = False,
                  proxy: BrowserProxy | None = None) -> ServerSeed:
        try:
            async with asyncio.timeout(self.timeout):  # type: ignore[attr-defined]
                exchange = SDKExchange(self.diagnostics, proxy=proxy)
                events = asyncio.create_task(exchange.run(protocol))
                acquire = asyncio.create_task(self.acquire(protocol, exchange, bundle, cookie, initial=initial))
                try:
                    done, _ = await asyncio.wait({events, acquire}, return_when=asyncio.FIRST_COMPLETED)
                    if events in done:
                        await events
                        raise SessionError("BROWSER_PROTOCOL")
                    return await acquire
                finally:
                    for task in (events, acquire):
                        task.cancel()
                    await asyncio.gather(events, acquire, return_exceptions=True)
                    exchange.proof.cancel()
        except TimeoutError:
            raise SessionError("SDK_TIMEOUT") from None
        except (KeyError, TypeError, ValueError, AttributeError):
            raise SessionError("BROWSER_PROTOCOL") from None

    async def acquire(
        self, protocol: CaptureProtocol, exchange: SDKExchange,
        original: SessionBundle | SDKBootstrap, previous_cookie: SDKCookie | None,
        *, initial: bool = False,
    ) -> ServerSeed:
        await protocol.command("Network.enable")
        await protocol.command("Network.setCacheDisabled", {"cacheDisabled": True})
        await protocol.command("Network.setBypassServiceWorker", {"bypass": True})
        if previous_cookie is not None:
            previous_cookie.require_fresh(self.clock())
            await protocol.command("Network.setCookies", {"cookies": [previous_cookie.to_browser_cookie()]})
        await protocol.command("Page.enable")
        if exchange.proxy_auth is None:
            await protocol.command("Fetch.enable", {"patterns": [{
                "urlPattern": BrowserSession.PAGE, "resourceType": "Document", "requestStage": "Request",
            }]})
        else:
            # The SDK and its subrequests can trigger the proxy challenge.
            await protocol.command("Fetch.enable", {"handleAuthRequests": True})
        await protocol.command("Page.navigate", {"url": BrowserSession.PAGE})
        await exchange.loaded.wait()
        result = await protocol.command("Runtime.evaluate", {"expression": "navigator.userAgent", "returnByValue": True})
        user_agent = result["result"]["value"]
        result = await protocol.command("Runtime.evaluate", {"expression": "globalThis"})
        headers = self.issuance_headers(original)
        result = await protocol.command("Runtime.callFunctionOn", {
            "objectId": result["result"]["objectId"], "functionDeclaration": self.SCRIPT,
            "arguments": [{"value": headers}, {"value": self.SDK_URL}],
            "awaitPromise": True, "returnByValue": True,
        }, timeout=self.timeout)
        acquired = result.get("result", {}).get("value")
        if (result.get("exceptionDetails") or not isinstance(acquired, dict)
                or acquired.get("failure") or acquired.get("status") != 200):
            # issuance_fetch covers timeouts, response parsing and network errors.
            # Only report a specific cause for an unambiguous browser signal.
            failure = acquired.get("failure") if isinstance(acquired, dict) else None
            reason = "sdk_script" if failure == "sdk_script" else "timeout" if failure == "sdk_timeout" else "unknown"
            raise SessionError("SDK_ISSUANCE", reason=reason)
        data = acquired.get("data")
        observed = await exchange.proof
        if (not isinstance(data, dict) or not isinstance(observed, dict)
                or data.get("token") != observed.get("token")
                or data.get("expiration") != observed.get("expiration")
                or type(data.get("expiration")) not in (int, float)):
            raise SessionError("SDK_ISSUANCE")
        bundle = SessionBundle.from_dict({
            "version": 1, "captured_at": self.clock(), "expires_at": data["expiration"] / 1000,
            "user_agent": user_agent, "headers": {**original.headers, "client-integrity": data.get("token")},
        }, now=self.clock())
        minimum_expiry = self.clock() + 30
        if previous_cookie is not None and not initial and isinstance(original, SessionBundle):
            minimum_expiry = max(minimum_expiry, original.expires_at)
        if (bundle.headers["client-integrity"] == original.headers.get("client-integrity")
                or bundle.expires_at <= minimum_expiry):
            raise SessionError("REPLAY")
        result = await protocol.command("Network.getCookies", {"urls": [SDKCookie.URL]})
        cookie = SDKCookie.from_browser(result.get("cookies"), now=self.clock())
        if cookie.expires_at <= max(previous_cookie.expires_at if previous_cookie and not initial else 0, bundle.expires_at):
            raise SessionError("SDK_COOKIE")
        return ServerSeed(bundle, cookie)


class SDKIssuer:
    """Renew only fresh SDK seeds in an owned temporary server browser."""

    def __init__(self, browser: BrowserOwner, *, clock: Callable[[], float] = time.time, timeout: float = 120,
                 diagnostics: Diagnostics | None = None, proxy: Callable[[], str | None] = lambda: None):
        self.browser, self.clock, self.timeout = browser, clock, timeout
        self.diagnostics, self.proxy = diagnostics, proxy

    @property
    def headless_fallback(self) -> bool:
        return getattr(self.browser, "headless_fallback", False)

    async def issue(self, seed: ServerSeed, *, initial: bool = False) -> ServerSeed:
        seed.cookie.require_fresh(self.clock())
        return await self.acquire(seed.bundle, seed.cookie, initial=initial)

    async def bootstrap(self, token: str) -> ServerSeed:
        return await self.acquire(SDKBootstrap.from_token(token), initial=True)

    async def acquire(self, context: SessionBundle | SDKBootstrap, cookie: SDKCookie | None = None,
                      *, initial: bool) -> ServerSeed:
        proxy = BrowserProxy.from_setting(self.proxy())
        events = SDKAcquisition.EVENTS
        if proxy is not None and proxy.username is not None:
            events = events | {"Fetch.authRequired"}
        browser_session = self.browser.start(proxy=proxy) if proxy is not None else self.browser.start()
        async with (browser_session as browser, browser.target(extra_events=events) as protocol):
            return await SDKAcquisition(clock=self.clock, timeout=self.timeout, diagnostics=self.diagnostics).run(
                protocol, context, cookie, initial=initial, proxy=proxy,
            )


class ServerContextSource:
    """Keep only independently validated state, ready for another server restart."""

    def __init__(
        self, path: Path, issuer: SDKIssuer, user_id: int, *,
        transport: SessionTransport | None = None, clock: Callable[[], float] = time.time,
    ):
        self.file, self.issuer, self.user_id = PrivateSessionFile(path), issuer, user_id
        self.transport, self.clock = transport or SessionTransport(), clock

    async def capture(self) -> SessionBundle:
        seed = ServerSeed.from_dict(self.file.read(), now=self.clock())
        renewed = await self.issuer.issue(seed)
        try:
            renewed.bundle.require_fresh(self.clock())
            await self.transport.validate(renewed.bundle, self.user_id)
            renewed.bundle.require_fresh(self.clock())
            self.file.write(renewed.to_dict())
            return renewed.bundle
        finally:
            await self.transport.close()


class ServerRenewalHelper:
    @staticmethod
    async def serve(args: argparse.Namespace) -> None:
        loop, task = asyncio.get_running_loop(), asyncio.current_task()
        assert task is not None
        if os.name == "posix":
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
        try:
            await ServerRenewalHelper.run(args)
        finally:
            if os.name == "posix":
                loop.remove_signal_handler(signal.SIGTERM)

    @staticmethod
    async def run(args: argparse.Namespace) -> None:
        connection = RenewalConnection.from_dict(PrivateSessionFile(Path(args.connection)).read())
        # Fail invalid configuration before entering retries or starting Chromium.
        seed = ServerSeed.from_dict(PrivateSessionFile(Path(args.seed)).read())
        seed.cookie.require_fresh(time.time())
        source = ServerContextSource(
            Path(args.seed), SDKIssuer(OwnedChromium(args.chromium, no_sandbox=args.no_sandbox)), connection.user_id,
        )
        sender = RenewalSender(connection)
        if args.once:
            result = await sender.send(await source.capture())
            print(json.dumps({"event": "renewed", **result}), flush=True)
        else:
            await RenewalLoop(source, sender, renew_before=args.renew_before).run()

    @staticmethod
    def main() -> None:
        parser = argparse.ArgumentParser(description="Renew Twitch integrity on the server from a one-time private SDK seed.")
        parser.add_argument("--seed", required=True)
        parser.add_argument("--connection", required=True)
        parser.add_argument("--chromium", default="chromium")
        parser.add_argument("--no-sandbox", action="store_true", help="Required when running Chromium as root in the optional helper container.")
        parser.add_argument("--renew-before", type=int, default=300)
        parser.add_argument("--once", action="store_true", help="Validate and deliver one renewal, then exit.")
        try:
            asyncio.run(ServerRenewalHelper.serve(parser.parse_args()))
        except SessionError as error:
            parser.exit(1, f"SESSION_{error.code}\n")
        except KeyboardInterrupt:
            parser.exit(130)
        except asyncio.CancelledError:
            parser.exit(143)


if __name__ == "__main__":
    ServerRenewalHelper.main()
