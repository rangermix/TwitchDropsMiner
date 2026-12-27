"""
HTTP client for Twitch API requests.

Handles HTTP session management, request retries, and connection quality settings.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import abc
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import aiohttp
from yarl import URL

from src.config import COOKIES_PATH
from src.config.settings import CONNECTION_QUALITY_RANGE
from src.exceptions import ExitRequest, RequestException, RequestInvalid
from src.i18n import _
from src.utils import ExponentialBackoff, proxy_connector, request_proxy, socks_proxy


if TYPE_CHECKING:
    from src.config import ClientInfo
    from src.config.settings import Settings
    from src.core.client import Twitch
    from src.diagnostics import Diagnostics
    from src.web.gui_manager import WebGUIManager


logger = logging.getLogger("TwitchDrops")


class HTTPClient:
    """
    Manages HTTP session and handles request retries with exponential backoff.

    This client provides:
    - Session management with cookie persistence
    - Automatic request retries on connection errors
    - Connection quality-based timeout configuration
    - Proxy support
    """

    def __init__(
        self,
        settings: Settings,
        gui: WebGUIManager,
        twitch: Twitch,
        client_type: ClientInfo,
        *, diagnostics: Diagnostics | None = None,
    ):
        """
        Initialize the HTTP client.

        Parameters
        ----------
        settings : Settings
            Application settings for connection quality and proxy configuration
        gui : WebGUIManager
            GUI manager for user notifications
        twitch : Twitch
            Twitch client for state checking
        client_type : ClientInfo
            Client type information (User-Agent, Client-ID, etc.)
        """
        self.settings = settings
        self.gui = gui
        self._twitch = twitch
        self._client_type = client_type
        self._session: aiohttp.ClientSession | None = None
        self._session_socks: str | None = None
        self._retired_sessions: list[aiohttp.ClientSession] = []
        self._browser_mode = False
        self._diagnostics = diagnostics

    def enable_browser_mode(self, client_type: ClientInfo) -> None:
        """Use anonymous metadata HTTP alongside browser-owned authenticated GQL.

        Preserve the Android cookie file exactly. It must never contain web
        credentials, and its cookies must not be sent under the browser identity.
        """
        self._browser_mode = True
        self._client_type = client_type
        if self._session is not None:
            self._session.cookie_jar.clear()
            self._session.headers["User-Agent"] = client_type.USER_AGENT

    async def get_session(self) -> aiohttp.ClientSession:
        """
        Get or create the HTTP session.

        Returns
        -------
        aiohttp.ClientSession
            The active HTTP session

        Raises
        ------
        RuntimeError
            If the session is closed
        """
        socks = socks_proxy(self.settings.proxy)
        if (session := self._session) is not None:
            if session.closed:
                raise RuntimeError("Session is closed")
            if socks == self._session_socks:
                return session
            cookie_jar = session.cookie_jar
        else:
            # Load cookies
            cookie_jar = aiohttp.CookieJar()
            try:
                if not self._browser_mode and COOKIES_PATH.exists():
                    cookie_jar.load(COOKIES_PATH)
            except Exception:
                # If loading cookies fails, clear the jar and continue
                cookie_jar.clear()

        # Create timeouts based on connection quality
        minimum, maximum = CONNECTION_QUALITY_RANGE
        connection_quality = self.settings.connection_quality
        if connection_quality < minimum:
            connection_quality = self.settings.connection_quality = minimum
        elif connection_quality > maximum:
            connection_quality = self.settings.connection_quality = maximum

        timeout = aiohttp.ClientTimeout(
            sock_connect=5 * connection_quality,
            total=10 * connection_quality,
        )

        # Create session with connection pooling
        connector = proxy_connector(socks, limit=50) or aiohttp.TCPConnector(limit=50)
        if session is not None:
            # A SOCKS proxy lives in the session's connector, so a changed one needs a new
            # session. Keep the old one open for requests and websockets still using it.
            self._retired_sessions.append(session)
        self._session_socks = socks
        self._session = aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            cookie_jar=cookie_jar,
            headers={"User-Agent": self._client_type.USER_AGENT},
        )
        return self._session

    @asynccontextmanager
    async def request(
        self,
        method: str,
        url: URL | str,
        *,
        invalidate_after: datetime | None = None,
        single_attempt: bool = False,
        check_dispatch: abc.Callable[[], None] | None = None,
        loads: abc.Callable[[str], Any] = json.loads,
        **kwargs,
    ) -> abc.AsyncIterator[aiohttp.ClientResponse]:
        """
        Make an HTTP request with automatic retries.

        Parameters
        ----------
        method : str
            HTTP method (GET, POST, etc.)
        url : URL | str
            Request URL
        invalidate_after : datetime | None, optional
            Datetime after which the request should not be retried
        check_dispatch : callable, optional
            Recheck whether to send the request after acquiring the session and before each attempt
        **kwargs
            Additional arguments passed to aiohttp.ClientSession.request

        Yields
        ------
        aiohttp.ClientResponse
            The HTTP response

        Raises
        ------
        ExitRequest
            If the application is closing
        RequestInvalid
            If the request expires during retry loop
        aiohttp.ClientConnectorCertificateError
            If SSL verification fails
        """
        session = await self.get_session()
        method = method.upper()

        if "proxy" not in kwargs and (proxy := request_proxy(self.settings.proxy)):
            kwargs["proxy"] = proxy
        if single_attempt:
            kwargs["allow_redirects"] = False

        logger.debug("Request: %s", method)
        session_timeout = timedelta(seconds=session.timeout.total or 0)
        backoff = ExponentialBackoff(maximum=3 * 60)

        for delay in backoff:
            from src.config import State

            if self._twitch._state == State.EXIT:
                raise ExitRequest()
            elif (
                invalidate_after is not None
                # Account for expiration landing during the request
                and datetime.now(UTC) >= (invalidate_after - session_timeout)
            ):
                raise RequestInvalid()

            if check_dispatch is not None:
                check_dispatch()
            try:
                response: aiohttp.ClientResponse | None = None
                response = await session.request(method, url, **kwargs)
                assert response is not None
                logger.debug("Response status: %s", response.status)

                if single_attempt and response.status != 200:
                    if self._diagnostics is not None:
                        self._diagnostics.record_http(method, url, response.status)
                    raise RequestException("Unconfirmed HTTP response")
                if response.status < 500:
                    # Pre-read the response to avoid getting errors outside the context manager
                    raw_response = await response.read()
                    if self._diagnostics is not None:
                        self._diagnostics.record_http(method, url, response.status,
                                                      body=raw_response, operations=kwargs.get("json"),
                                                      loads=loads)
                    yield response
                    return

                if self._diagnostics is not None:
                    self._diagnostics.record_http(method, url, response.status)
                self.gui.print(_.t["error"]["site_down"].format(seconds=round(delay)))
            except aiohttp.ClientConnectorCertificateError:
                # SSL verification failures should not be retried
                if self._diagnostics is not None:
                    self._diagnostics.record(self._diagnostics.endpoint(url, method), outcome="tls")
                if single_attempt:
                    raise RequestException("Unconfirmed HTTP response") from None
                raise
            except (TimeoutError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError) as error:
                # Connection problems, retry with backoff
                if self._diagnostics is not None:
                    self._diagnostics.record(self._diagnostics.endpoint(url, method),
                                             outcome="timeout" if isinstance(error, TimeoutError) else "connection")
                if single_attempt:
                    raise RequestException("Unconfirmed HTTP response") from None
                if backoff.steps > 1:
                    # Don't show quick retries to the user
                    self.gui.print(_.t["error"]["no_connection"].format(seconds=round(delay)))
            except (aiohttp.ClientError, ValueError):
                if single_attempt:
                    raise RequestException("Unconfirmed HTTP response") from None
                raise
            finally:
                if response is not None:
                    response.release()

            # Wait for the backoff delay
            await asyncio.sleep(delay)

    async def close(self) -> None:
        """
        Close the HTTP session and save cookies.

        This should be called during application shutdown.
        """
        if self._session is not None:
            cookie_jar = self._session.cookie_jar
            assert isinstance(cookie_jar, aiohttp.CookieJar)

            # Clear empty cookie entries before saving
            # NOTE: Unfortunately, aiohttp provides no easy way of clearing empty cookies,
            # so we need to access the private '_cookies' attribute
            for cookie_key, cookie in list(cookie_jar._cookies.items()):
                if not cookie:
                    del cookie_jar._cookies[cookie_key]

            if not self._browser_mode:
                cookie_jar.save(COOKIES_PATH)
            await self._session.close()
            self._session = None
        while self._retired_sessions:
            await self._retired_sessions.pop().close()
