from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from time import monotonic, time
from typing import TYPE_CHECKING

import aiohttp

from src.config import PING_INTERVAL, PING_TIMEOUT, WS_TOPICS_LIMIT
from src.exceptions import WebsocketClosed
from src.i18n import _
from src.utils import (
    CHARS_ASCII,
    AwaitableValue,
    ExponentialBackoff,
    chunk,
    create_nonce,
    json_minify,
    mask_url_password,
    request_proxy,
    task_wrapper,
)


if TYPE_CHECKING:
    from src.config import JsonType, WebsocketTopic
    from src.core.client import Twitch
    from src.web.gui_manager import WebsocketStatus


WSMsgType = aiohttp.WSMsgType
logger = logging.getLogger("TwitchDrops")
ws_logger = logging.getLogger("TwitchDrops.websocket")


class Websocket:
    """
    Manages a single websocket connection to Twitch's PubSub service.

    Handles connection lifecycle, topic subscriptions, ping/pong heartbeat,
    and message routing to registered topic handlers.
    """

    def __init__(self, pool, index: int):
        """
        Initialize a Websocket instance.

        Args:
            pool: WebsocketPool instance that owns this websocket
            index: Numeric index for logging and identification
        """
        from src.websocket.pool import WebsocketPool

        self._pool: WebsocketPool = pool
        self._twitch: Twitch = pool._twitch
        self._ws_gui: WebsocketStatus | None = self._twitch.gui.websockets
        self._state_lock = asyncio.Lock()
        # websocket index
        self._idx: int = index
        # current websocket connection
        self._ws: AwaitableValue[aiohttp.ClientWebSocketResponse] = AwaitableValue()
        # set when the websocket needs to be closed or reconnect
        self._closed = asyncio.Event()
        self._reconnect_requested = asyncio.Event()
        # set when the topics changed
        self._topics_changed = asyncio.Event()
        # ping timestamps
        self._next_ping: float = time()
        self._max_pong: float = self._next_ping + PING_TIMEOUT.total_seconds()
        # main task, responsible for receiving messages, sending them, and websocket ping
        self._handle_task: asyncio.Task[None] | None = None
        self._callback_tasks: dict[asyncio.Task[None], str] = {}
        # topics stuff
        self.topics: dict[str, WebsocketTopic] = {}
        self._submitted: set[WebsocketTopic] = set()
        # Keep each optional LISTEN nonce after acknowledgment. The host clock can
        # move back, so two separate subscriptions can have the same timestamp.
        # Timed out or denied subscriptions are retried without reconnecting Drops.
        self._listens: dict[str, str | tuple[float, str]] = {}
        self._listen_due: dict[str, float] = {}
        # notify GUI
        self.set_status(_.t["gui"]["websocket"]["disconnected"])

    @property
    def connected(self) -> bool:
        """Check if the websocket is currently connected."""
        return self._ws.has_value()

    def wait_until_connected(self):
        """Wait until the websocket is connected."""
        return self._ws.wait()

    def listening_since(self, topic: str) -> float | None:
        """Start of the current uninterrupted, acknowledged subscription, if any."""
        confirmed = self.subscription(topic)
        return confirmed[0] if confirmed else None

    def subscription(self, topic: str) -> tuple[float, str] | None:
        """The current acknowledgment time and LISTEN nonce for this topic."""
        ws = self._ws.get_with_default(None)
        if (ws is None or ws.closed or self._closed.is_set() or self._reconnect_requested.is_set()
                or topic not in self.topics):
            return None
        confirmed = self._listens.get(topic)
        return confirmed if isinstance(confirmed, tuple) else None

    def has_pending_message(self, topic: str, *, excluding: asyncio.Task) -> bool:
        """A received message may still be waiting for its callback's first turn."""
        return any(
            name == topic and task is not excluding and not task.done()
            for task, name in self._callback_tasks.items()
        )

    def set_status(self, status: str | None = None, refresh_topics: bool = False):
        """
        Update the websocket status in the GUI.

        Args:
            status: New status message, or None to keep current
            refresh_topics: If True, update the topic count in the GUI
        """
        if self._ws_gui is not None:
            self._ws_gui.update(
                self._idx, status=status, topics=(len(self.topics) if refresh_topics else None)
            )

    def retire(self) -> None:
        """Release the status slot before another socket can be assigned this index."""
        # The pool may reuse the callback on a new socket before stop() can run.
        self._closed.set()
        if self._ws_gui is not None:
            self._ws_gui.remove(self._idx, _.t["gui"]["websocket"]["disconnected"])
            self._ws_gui = None

    def request_reconnect(self):
        """Request a websocket reconnection."""
        # reset our ping interval, so we send a PING after reconnect right away
        self._next_ping = time()
        self._reconnect_requested.set()

    async def start(self):
        """Start the websocket connection and wait until connected."""
        async with self._state_lock:
            self.start_nowait()
            await self.wait_until_connected()

    def start_nowait(self):
        """Start the websocket connection without waiting."""
        if self._handle_task is None or self._handle_task.done():
            self._handle_task = asyncio.create_task(self._handle())

    async def stop(self, *, remove: bool = False):
        """
        Stop the websocket connection.

        Args:
            remove: If True, clear topics and remove from GUI
        """
        if remove:
            self.retire()
        async with self._state_lock:
            self._closed.set()
            ws = self._ws.get_with_default(None)
            if ws is not None:
                self.set_status(_.t["gui"]["websocket"]["disconnecting"])
                await ws.close()
            if self._handle_task is not None:
                with suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(self._handle_task, timeout=2)
                self._handle_task = None
            callbacks = tuple(self._callback_tasks)
            for task in callbacks:
                task.cancel()
            await asyncio.gather(*callbacks, return_exceptions=True)
            if remove:
                self.topics.clear()
                self._topics_changed.set()

    def stop_nowait(self, *, remove: bool = False):
        """
        Stop the websocket connection without waiting.

        Args:
            remove: If True, clear topics and remove from GUI
        """
        if remove:
            self.retire()
        asyncio.create_task(self.stop(remove=remove))

    async def _backoff_connect(self, ws_url: str, **kwargs):
        """
        Connect to websocket with exponential backoff retry logic.

        Args:
            ws_url: Websocket URL to connect to
            **kwargs: Additional arguments passed to ExponentialBackoff

        Yields:
            Connected websocket instances
        """
        backoff = ExponentialBackoff(**kwargs)
        logged_proxy: object = object()
        for delay in backoff:
            # Read both per attempt so a reconnect follows a changed proxy setting.
            proxy = self._twitch.settings.proxy or None
            if proxy != logged_proxy:
                logged_proxy = proxy
                ws_logger.info(
                    f"Websocket[{self._idx}] connecting with "
                    f"{'no' if proxy is None else mask_url_password(proxy)} proxy"
                )
            try:
                session = await self._twitch.get_session()
                async with session.ws_connect(ws_url, proxy=request_proxy(proxy)) as websocket:
                    yield websocket
                    backoff.reset()
            except (TimeoutError, aiohttp.ClientResponseError, aiohttp.ClientConnectionError):
                ws_logger.info(
                    f"Websocket[{self._idx}] connection problem (sleep: {round(delay)}s)"
                )
                await asyncio.sleep(delay)
            except RuntimeError:
                ws_logger.warning(
                    f"Websocket[{self._idx}] exiting backoff connect loop "
                    "because session is closed (RuntimeError)"
                )
                break

    @task_wrapper(critical=True)
    async def _handle(self):
        """Main websocket handler that manages connection lifecycle and message processing."""
        # ensure we're logged in before connecting
        self.set_status(_.t["gui"]["websocket"]["initializing"])
        await self._twitch.wait_until_login()
        self.set_status(_.t["gui"]["websocket"]["connecting"])
        ws_logger.debug(f"Websocket[{self._idx}] connecting...")
        self._closed.clear()
        # Connect/Reconnect loop
        async for websocket in self._backoff_connect(
            "wss://pubsub-edge.twitch.tv/v1",
            maximum=3 * 60,  # 3 minutes maximum backoff time
        ):
            self._ws.set(websocket)
            self._reconnect_requested.clear()
            # NOTE: _topics_changed doesn't start set,
            # because there's no initial topics we can sub to right away
            self.set_status(_.t["gui"]["websocket"]["connected"])
            ws_logger.debug(f"Websocket[{self._idx}] connected.")
            try:
                try:
                    while not self._reconnect_requested.is_set():
                        await self._handle_ping()
                        await self._handle_topics()
                        await self._handle_recv()
                finally:
                    self._ws.clear()
                    self._submitted.clear()
                    self._listens.clear()
                    self._listen_due.clear()
                    # The raid may end during a reconnect. Do not resume queued idle
                    # actions on a new connection. Normal Drops callbacks may finish.
                    for task, topic in self._callback_tasks.items():
                        if self._pool.is_optional(topic):
                            task.cancel()
                    # set _topics_changed to let the next WS connection resub to the topics
                    self._topics_changed.set()
                # A reconnect was requested
            except WebsocketClosed as exc:
                if exc.received:
                    # server closed the connection, not us - reconnect
                    ws_logger.warning(
                        f"Websocket[{self._idx}] to wss://pubsub-edge.twitch.tv/v1 closed unexpectedly: {websocket.close_code}"
                    )
                elif self._closed.is_set():
                    # we closed it - exit
                    ws_logger.debug(
                        f"Websocket[{self._idx}] to wss://pubsub-edge.twitch.tv/v1 stopped."
                    )
                    self.set_status(_.t["gui"]["websocket"]["disconnected"])
                    return
            except Exception:
                ws_logger.exception(
                    f"Exception in Websocket[{self._idx}] to wss://pubsub-edge.twitch.tv/v1"
                )
            self.set_status(_.t["gui"]["websocket"]["reconnecting"])
            ws_logger.warning(
                f"Websocket[{self._idx}] to wss://pubsub-edge.twitch.tv/v1 reconnecting..."
            )

    async def _handle_ping(self):
        """Handle ping/pong heartbeat to keep connection alive."""
        now = time()
        if now >= self._next_ping:
            self._next_ping = now + PING_INTERVAL.total_seconds()
            self._max_pong = now + PING_TIMEOUT.total_seconds()  # wait for a PONG for up to 10s
            await self.send({"type": "PING"})
        elif now >= self._max_pong:
            # it's been more than 10s and there was no PONG
            ws_logger.warning(f"Websocket[{self._idx}] didn't receive a PONG, reconnecting...")
            self.request_reconnect()

    async def _handle_topics(self):
        """Handle topic subscription changes (LISTEN/UNLISTEN messages)."""
        due = {name for name, deadline in self._listen_due.items() if monotonic() >= deadline}
        if not self._topics_changed.is_set() and not due:
            # nothing to do
            return
        self._topics_changed.clear()
        auth_state = await self._twitch.get_auth()
        current: set[WebsocketTopic] = set(self.topics.values())
        # Names can match across two broadcasts or an off/on toggle. A different
        # optional callback needs a new wire subscription and its own confirmation.
        renewed = {
            topic for topic in self._submitted
            if topic.optional and (self.topics.get(str(topic)) is not topic or str(topic) in due)
        }
        removed = self._submitted - current | renewed
        added = current - (self._submitted - renewed)
        # A rejected optional topic must never take the Drops subscription with it.
        for action, changes in (("UNLISTEN", removed), ("LISTEN", added)):
            for optional in (False, True):
                names = [str(topic) for topic in changes if topic.optional == optional]
                for topics in chunk(names, 10):
                    await self.send({
                        "type": action, "data": {"topics": topics, "auth_token": auth_state.access_token},
                    })
        self._submitted = current

    async def _gather_recv(self, messages: list[JsonType], timeout: float = 0.5):
        """
        Gather incoming messages over the timeout specified.

        Args:
            messages: List to append received messages to (modified in-place)
            timeout: How long to gather messages for in seconds

        Raises:
            WebsocketClosed: When the websocket connection closes
        """
        ws = self._ws.get_with_default(None)
        assert ws is not None
        while True:
            raw_message: aiohttp.WSMessage = await ws.receive(timeout=timeout)
            # Frames can include account activity and channel identifiers.
            ws_logger.debug("Websocket[%s] received: %s", self._idx, raw_message.type.name)
            if raw_message.type is WSMsgType.TEXT:
                try:
                    message: JsonType = json.loads(raw_message.data)
                except ValueError:
                    if (diagnostics := getattr(self._twitch, "diagnostics", None)) is not None:
                        diagnostics.record("twitch_websocket", outcome="decode")
                    raise
                if (diagnostics := getattr(self._twitch, "diagnostics", None)) is not None:
                    diagnostics.record("twitch_websocket", message)
                if not isinstance(message, dict):
                    continue
                messages.append(message)
                # Busy streams may never pause for a read timeout. Route time-sensitive
                # events now, before a raid ends or the next idle channel takes over.
                data = message.get("data")
                topic = data.get("topic") if isinstance(data, dict) else None
                if message.get("type") == "MESSAGE" and isinstance(topic, str) and self._pool.is_optional(topic):
                    return
                if message.get("type") == "RESPONSE" and message.get("nonce") in self._listens.values():
                    return
            elif raw_message.type is WSMsgType.CLOSE:
                if (diagnostics := getattr(self._twitch, "diagnostics", None)) is not None:
                    diagnostics.record("twitch_websocket", outcome="connection")
                raise WebsocketClosed(received=True, raw_message=raw_message.data)
            elif raw_message.type is WSMsgType.CLOSED:
                if (diagnostics := getattr(self._twitch, "diagnostics", None)) is not None:
                    diagnostics.record("twitch_websocket", outcome="connection")
                raise WebsocketClosed(received=False, raw_message=raw_message.data)
            elif raw_message.type is WSMsgType.CLOSING:
                pass  # skip these
            elif raw_message.type is WSMsgType.ERROR:
                if (diagnostics := getattr(self._twitch, "diagnostics", None)) is not None:
                    diagnostics.record("twitch_websocket", outcome="connection")
                ws_logger.error("Websocket[%s] error: %s", self._idx, type(raw_message.data).__name__)
                raise WebsocketClosed(raw_message=raw_message.data)
            else:
                ws_logger.error("Websocket[%s] unknown frame: %s", self._idx, raw_message.type.name)

    def _handle_message(self, message, subscriptions: dict[str, WebsocketTopic] | None = None):
        """
        Route a received MESSAGE to the appropriate topic handler.

        Args:
            message: Websocket message dict with topic and message data
            subscriptions: Original subscriptions at the start of this receive batch
        """
        # request the assigned topic to process the response
        data = message.get("data")
        if not isinstance(data, dict) or not isinstance(name := data.get("topic"), str):
            return
        topic = self.topics.get(name)
        if topic is None or self._closed.is_set():
            return
        if self._pool.is_optional(name):
            # A disable and re-enable can reuse the name while receiving this batch.
            if (subscriptions is not None and subscriptions.get(name) is not topic
                    or self.listening_since(name) is None):
                return
            # A corrupt optional event must never discard a pending Drops callback.
            try:
                raw = data.get("message")
                if not isinstance(raw, str):
                    raise ValueError
                event = json.loads(raw)
                if not isinstance(event, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                self._pool.invalidate_optional(name)
                return
        else:
            event = json.loads(data["message"])
        task = asyncio.create_task(topic(event))
        self._callback_tasks[task] = name
        task.add_done_callback(self._callback_tasks.pop)

    async def _handle_recv(self):
        """Handle receiving and processing messages from the websocket."""
        # listen over 0.5s for incoming messages
        messages: list[JsonType] = []
        subscriptions = self.topics.copy()
        with suppress(TimeoutError):
            await self._gather_recv(messages, timeout=0.5)
        # process them
        for message in messages:
            msg_type = message.get("type")
            if msg_type == "MESSAGE":
                self._handle_message(message, subscriptions)
            elif msg_type == "PONG":
                # move the timestamp to something much later
                self._max_pong = self._next_ping
            elif msg_type == "RESPONSE":
                nonce = message.get("nonce")
                if isinstance(nonce, str) and nonce:
                    for name, pending in list(self._listens.items()):
                        if pending == nonce:
                            if message.get("error") == "" and self._listen_due[name] > monotonic():
                                self._listens[name] = (time(), nonce)
                                del self._listen_due[name]
                            else:
                                del self._listens[name]
            elif msg_type == "RECONNECT":
                # We've received a reconnect request
                ws_logger.warning(f"Websocket[{self._idx}] requested reconnect.")
                self.request_reconnect()
            else:
                ws_logger.warning("Websocket[%s] received an unknown envelope", self._idx)

    def add_topics(self, topics_set: set[WebsocketTopic]):
        """
        Add topics to this websocket, up to the limit.

        Args:
            topics_set: Set of topics to add (modified in-place, removing added topics)
        """
        changed: bool = False
        while topics_set and len(self.topics) < WS_TOPICS_LIMIT:
            topic = topics_set.pop()
            self.topics[str(topic)] = topic
            changed = True
        if changed:
            self._topics_changed.set()
            self.set_status(refresh_topics=True)

    def remove_topics(self, topics_set: set[str]):
        """
        Remove topics from this websocket.

        Args:
            topics_set: Set of topic strings to remove (modified in-place)
        """
        existing = topics_set.intersection(self.topics.keys())
        if not existing:
            # nothing to remove from here
            return
        topics_set.difference_update(existing)
        for topic in existing:
            del self.topics[topic]
            self._listens.pop(topic, None)
            self._listen_due.pop(topic, None)
        self._topics_changed.set()
        self.set_status(refresh_topics=True)

    async def send(self, message: JsonType):
        """
        Send a JSON message to the websocket.

        Args:
            message: JSON-serializable message dict
        """
        ws = self._ws.get_with_default(None)
        assert ws is not None
        if message["type"] != "PING":
            message["nonce"] = create_nonce(CHARS_ASCII, 30)
        listening = {
            name: topic for name in message["data"]["topics"]
            if (topic := self.topics.get(name)) is not None and topic.optional
        } if message["type"] == "LISTEN" else {}
        await ws.send_json(message, dumps=json_minify)
        for name, topic in listening.items():
            if self.topics.get(name) is topic:
                self._listens[name] = message["nonce"]
                self._listen_due[name] = monotonic() + 30
        if message["type"] == "UNLISTEN":
            for name in message["data"]["topics"]:
                self._listens.pop(name, None)
                self._listen_due.pop(name, None)
        # LISTEN/UNLISTEN contain OAuth credentials; never log their payloads.
        ws_logger.debug("Websocket[%s] sent: %s", self._idx, message["type"])
