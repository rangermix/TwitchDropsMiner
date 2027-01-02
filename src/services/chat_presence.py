"""Optional read-only IRC presence on the successfully watched idle channel."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from time import monotonic
from typing import TYPE_CHECKING

import aiohttp

from src.api.gql_client import private_gql_discovery
from src.config import GQLRawQuery
from src.exceptions import ExitRequest
from src.utils import ExponentialBackoff, request_proxy


if TYPE_CHECKING:
    from src.core.client import Twitch
    from src.services.idle_watch import IdleChannel, IdleWatch


logger = logging.getLogger("TwitchDrops")
CHAT_HOST = "irc-ws.chat.twitch.tv"
LOGIN_QUERY = "query ChatPresenceLogin { currentUser { id login } }"
LOGIN = re.compile(r"[a-z0-9_]{1,25}")
TOKEN = re.compile(r"[A-Za-z0-9._~+/-]{1,512}={0,2}")


class ChatPresence:
    """Own one cancellable connection. No chat messages are sent, stored or logged."""

    def __init__(self, twitch: Twitch, idle: IdleWatch) -> None:
        self._twitch = twitch
        self._idle = idle
        self._task: asyncio.Task[None] | None = None
        self._channel: IdleChannel | None = None
        self._identity: tuple[int, bytes] | None = None
        self._refused: tuple[int, bytes] | None = None

    def cancel(self) -> None:
        """Stop immediately on a policy edit. Keep ownership until follow drains it."""
        self._identity = None
        if self._task and not self._task.cancelling():
            self._task.cancel()
        if getattr(self._twitch.settings, "join_chat", False) is not True:
            self._refused = None

    def reset(self) -> None:
        self.cancel()
        self._refused = None

    def _current_identity(self, channel: IdleChannel) -> tuple[int, bytes] | None:
        if not self._idle.may_act(channel, "join_chat") or not LOGIN.fullmatch(channel.login):
            return None
        auth = self._twitch._auth_state
        token = getattr(auth, "access_token", None)
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            return None
        # A refusal applies only to this login. Do not retain an extra copy of the token.
        return auth.user_id, hashlib.sha256(token.encode()).digest()

    async def follow(self, channel: IdleChannel | None) -> None:
        identity = self._current_identity(channel) if channel is not None else None
        task = self._task
        if task is not None:
            if (identity is not None and self._identity == identity and channel is self._channel
                    and not task.done() and not task.cancelling()):
                return
            self.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._task = self._channel = self._identity = None
        if channel is not None and identity is not None and identity != self._refused:
            self._channel, self._identity = channel, identity
            self._task = asyncio.create_task(self._run(channel))

    def _wanted(self, channel: IdleChannel) -> bool:
        return self._identity is not None and self._current_identity(channel) == self._identity

    async def _run(self, channel: IdleChannel) -> None:
        backoff = ExponentialBackoff(shift=3, maximum=300)
        while self._wanted(channel):
            started = monotonic()
            try:
                await self._session(channel)
            except ExitRequest:
                return
            except Exception as exc:
                # Optional failures cannot disrupt watching. Exceptions may include private data.
                logger.warning("Idle chat connection failed (%s)", type(exc).__name__)
            if self._refused == self._identity or not self._wanted(channel):
                return
            if monotonic() - started >= 60:
                backoff.reset()
            await asyncio.sleep(next(backoff))

    async def _session(self, channel: IdleChannel) -> None:
        with private_gql_discovery():
            async with asyncio.timeout(10):
                row = await self._twitch.gql_request(GQLRawQuery(LOGIN_QUERY))
        user = row["data"]["currentUser"]
        login = user["login"]
        auth = self._twitch._auth_state
        if (row.get("errors") or not self._wanted(channel) or user["id"] != str(auth.user_id)
                or not isinstance(login, str) or not LOGIN.fullmatch(login)):
            return
        session = await self._twitch.get_session()
        if not self._wanted(channel):
            return
        async with session.ws_connect(
            f"wss://{CHAT_HOST}", proxy=request_proxy(self._twitch.settings.proxy),
            max_msg_size=64 * 1024, timeout=aiohttp.ClientWSTimeout(ws_close=1),
        ) as ws:
            # Do not authenticate after a redirect to a different TLS endpoint.
            if getattr(ws.get_extra_info("ssl_object"), "server_hostname", None) != CHAT_HOST:
                return
            if not self._wanted(channel):
                return
            await ws.send_str(f"PASS oauth:{auth.access_token}")
            if not self._wanted(channel):
                return
            await ws.send_str(f"NICK {login}")
            if not self._wanted(channel):
                return
            await ws.send_str(f"JOIN #{channel.login}")
            while self._wanted(channel):
                # Discard the frame before the next await. Never echo untrusted text into IRC.
                action = self._control(await ws.receive(timeout=600))
                if action == "refused":
                    self._refused = self._identity
                    logger.warning("Twitch refused idle chat login. Waiting for a new login or opt-in.")
                    return
                if action == "reconnect":
                    return
                if action == "ping" and self._wanted(channel):
                    await ws.send_str("PONG :tmi.twitch.tv")

    @staticmethod
    def _control(message: aiohttp.WSMessage) -> str | None:
        if message.type is not aiohttp.WSMsgType.TEXT:
            return "reconnect"
        ping = False
        for line in message.data.split("\r\n"):
            if line.startswith(":tmi.twitch.tv NOTICE * :"):
                return "refused"
            if line == ":tmi.twitch.tv RECONNECT":
                return "reconnect"
            if line == "PING :tmi.twitch.tv":
                ping = True
        return "ping" if ping else None
