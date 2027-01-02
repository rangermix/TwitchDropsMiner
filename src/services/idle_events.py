"""Optional Twitch events for one confirmed idle stream."""

from __future__ import annotations

import asyncio
import logging
import re
from copy import copy
from time import monotonic
from typing import TYPE_CHECKING, Literal

import aiohttp

from src.config import DATA_DIR, GQL_OPERATIONS, WebsocketTopic
from src.exceptions import MinerException
from src.services.idle_ledger import IdleLedger
from src.services.predictions import Predictions


if TYPE_CHECKING:
    from collections.abc import Callable

    from src.config import GQLOperation, JsonType, TopicProcess
    from src.core.client import Twitch
    from src.services.idle_watch import IdleChannel, IdleWatch
    from src.websocket.websocket import Websocket


logger = logging.getLogger("TwitchDrops")


class IdleEvents:
    """Use free topic slots only. Invalidate callbacks before switching or draining."""

    def __init__(self, twitch: Twitch, idle: IdleWatch) -> None:
        self._twitch = twitch
        self._idle = idle
        self.ledger = IdleLedger(DATA_DIR / "idle-actions.sqlite3")
        self.predictions = Predictions(twitch, self)
        self.channel: IdleChannel | None = None
        self.user_id: int | None = None
        self._broadcast: int | None = None
        self._topics: list[WebsocketTopic] = []
        self._tasks: set[asyncio.Task] = set()
        self._raid: tuple[str, float, tuple[Websocket, float]] | None = None
        self._closed_raid: str | None = None

    @staticmethod
    def current_user(twitch: Twitch) -> int | None:
        """Bind consent and action dispatch to the same authenticated account."""
        auth = getattr(twitch, "_auth_state", None)
        if auth is None or auth.logged_in is not True or twitch._changing_auth:
            return None
        user_id = getattr(auth, "user_id", None)
        return user_id if type(user_id) is int and user_id > 0 else None

    def _registered(self, topic: WebsocketTopic, *, connected: bool = False) -> bool:
        return any(
            ws.topics.get(str(topic)) is topic and (not connected or ws.connected)
            for ws in self._twitch.websocket.websockets
        )

    def _raid_subscription(self, channel_id: int) -> tuple[Websocket, float] | None:
        # Pool compaction can move the same callback to another socket. Even an
        # immediate acknowledgment on that socket cannot authorize an old join.
        name = WebsocketTopic.as_str("Channel", "Raid", channel_id)
        for ws in self._twitch.websocket.websockets:
            if (since := ws.listening_since(name)) is not None:
                return ws, since
        return None

    def may_act(self, channel: IdleChannel, setting: str) -> bool:
        return (
            self.channel is channel
            and self._idle.may_act(channel, setting)
            and self.user_id is not None and self.user_id == self.current_user(self._twitch)
            and channel._stream is not None and self._broadcast == channel._stream.broadcast_id
            and self._twitch.websocket.running
            and all(self._registered(topic, connected=True) for topic in self._topics)
            and (setting != "join_raids" or self._raid_subscription(channel.id) is not None)
        )

    def _topic(
        self, category: Literal["Channel", "User"], name: str, target: int, process: TopicProcess,
        *, admit: Callable[[int, JsonType], bool] | None = None,
    ) -> WebsocketTopic:
        def queue(target_id: int, message: JsonType):
            # Withdraw pending sends as soon as a terminal event arrives. An async
            # handler alone could run after the next queued transport dispatch.
            accepted = admit is None or self._registered(topic) and admit(target_id, message)
            return receive(target_id, message, accepted)

        async def receive(target_id: int, message: JsonType, accepted: bool) -> None:
            # A queued callback can outlive an unsubscribe and a new subscription of the same name.
            if not accepted or not self._registered(topic):
                return
            task = asyncio.current_task()
            assert task is not None
            self._tasks.add(task)
            try:
                await process(target_id, message)
            except Exception as exc:
                # A failed optional callback must not expose its payload in a task traceback.
                logger.warning("Idle event failed (%s)", type(exc).__name__)
            finally:
                self._tasks.discard(task)

        topic = WebsocketTopic(category, name, target, queue)
        return topic

    def _wanted(self, channel: IdleChannel, user_id: int) -> list[WebsocketTopic]:
        topics = []
        if self._idle.may_act(channel, "join_raids"):
            topics.append(self._topic("Channel", "Raid", channel.id, self.process_raid, admit=self._accept_raid))
        if self._idle.may_act(channel, "predictions_enabled") and self.predictions.policy(user_id):
            # Never take the slot of an enabled raid listener for only half the pair.
            room = self._twitch.websocket.free_slots() + sum(self._registered(t) for t in self._topics)
            if room >= len(topics) + 2:
                topics.append(self._topic("User", "Predictions", user_id, self.predictions.process_account))
                topics.append(self._topic("Channel", "Predictions", channel.id, self.predictions.process_event))
        return topics

    def cancel(self) -> None:
        """Withdraw immediately, including requests still waiting for authentication."""
        self.predictions.cancel()
        registered = [str(topic) for topic in self._topics if self._registered(topic)]
        self._topics = []
        self.channel = self.user_id = self._broadcast = self._raid = None
        self._closed_raid = None
        if registered:
            self._twitch.websocket.remove_topics(registered)
        for task in self._tasks:
            task.cancel()

    async def follow(self, channel: IdleChannel | None) -> None:
        user_id = self.current_user(self._twitch) if channel is not None else None
        broadcast = channel._stream.broadcast_id if channel and channel._stream else None
        wanted = self._wanted(channel, user_id) if channel and user_id is not None else []
        if (
            wanted and self.channel is channel and self.user_id == user_id and self._broadcast == broadcast
            and wanted == self._topics and all(self._registered(t) for t in self._topics)
        ):
            return
        self.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if (
            channel is not None and wanted and user_id is not None
            and user_id == self.current_user(self._twitch) and channel._stream is not None
            and channel._stream.broadcast_id == broadcast
            and self._wanted(channel, user_id) == wanted
            and self._twitch.websocket.add_optional_topics(wanted, on_evict=self.cancel)
        ):
            self.channel, self.user_id, self._broadcast = channel, user_id, broadcast
            self._topics = wanted

    async def send(self, op: GQLOperation, allowed: Callable[[], bool]) -> JsonType | None:
        """One attempt. Recheck eligibility at the HTTP or browser transport boundary."""
        topics = self._topics
        request = copy(op)
        request.single_attempt = True
        request.dispatch_allowed = lambda: (
            self._topics is topics and bool(topics)
            and (op.dispatch_allowed is None or op.dispatch_allowed()) and allowed()
        )
        if not request.dispatch_allowed():
            return None
        try:
            return await asyncio.wait_for(self._twitch.gql_request(request), timeout=15)
        except (MinerException, aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("Idle action unconfirmed (%s)", type(exc).__name__)
            return None

    def _accept_raid(self, channel_id: int, message: JsonType) -> bool:
        """Observe ends even while an inventory refresh temporarily prevents dispatch."""
        channel = self.channel
        if channel is None or channel.id != channel_id or not isinstance(message, dict):
            return False
        raid = message.get("raid", {})
        if not isinstance(raid, dict):
            return False
        source = raid.get("source_id", channel_id)
        if source != str(channel_id) and not (type(source) is int and source == channel_id):
            return False
        raid_id = raid.get("id")
        if "id" in raid and (
            not isinstance(raid_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", raid_id)
        ):
            return False
        if message.get("type") in ("raid_go_v2", "raid_cancel_v2"):
            # Some terminal notifications have no ID. Only those end whichever raid
            # is current. A delayed terminal for an older ID must leave a new one alone.
            if raid_id is None and self._raid:
                raid_id = self._raid[0]
            if raid_id is not None:
                self._closed_raid = raid_id
                if self._raid and self._raid[0] == raid_id:
                    self._raid = None
            return False
        if (
            message.get("type") != "raid_update_v2" or raid_id is None
            or raid_id == self._closed_raid or (self._raid and self._raid[0] == raid_id)
            or not self.may_act(channel, "join_raids")
            or (subscription := self._raid_subscription(channel_id)) is None
        ):
            return False
        self._raid = (raid_id, monotonic() + 10, subscription)
        return True

    async def process_raid(self, channel_id: int, message: JsonType) -> None:
        """Join once. No channel selection, following, chat or target lookup."""
        channel, user_id, attempt = self.channel, self.user_id, self._raid
        if (
            channel is None or channel.id != channel_id or user_id is None or attempt is None
            or message["raid"]["id"] != attempt[0] or not self.may_act(channel, "join_raids")
        ):
            return
        raid_id, deadline, subscription = attempt
        if subscription != self._raid_subscription(channel_id):
            return
        if not await self.ledger.reserve("raid", user_id, raid_id):
            return
        await self.send(
            GQL_OPERATIONS["JoinRaid"].with_variables({"input": {"raidID": raid_id}}),
            lambda: (
                self._raid is attempt and self.user_id == user_id
                and subscription == self._raid_subscription(channel_id)
                and monotonic() < deadline and self.may_act(channel, "join_raids")
            ),
        )
