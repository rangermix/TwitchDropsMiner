"""Channel points tab: the listed channels, the points log and the separate pause."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from src.i18n.translator import _


if TYPE_CHECKING:
    from src.core.client import Twitch
    from src.web.managers.broadcaster import WebSocketBroadcaster
    from src.web.managers.console import ConsoleOutputManager


HISTORY_EMIT_SECONDS = 60


class PointsManager:
    """State of the channel points tab and its log, broadcast to web clients when it changes.

    The idle watch service owns the balances and the pause flag; this manager keeps the last gain
    of each listed channel and turns both into the `points_update` state.
    """

    def __init__(self, broadcaster: WebSocketBroadcaster, twitch: Twitch, log: ConsoleOutputManager):
        self._broadcaster = broadcaster
        self._twitch = twitch
        self._log = log
        # login -> {"points", "reason", "at"} of the last gain
        self._gains: dict[str, dict[str, Any]] = {}
        # login -> channel id, so a known balance stays shown after a cleanup untracks the channel
        self._ids: dict[str, int] = {}
        self._sent: dict[str, Any] | None = None
        # revision and time of the last points_history message: at most one a minute
        self._history_sent: tuple[int, float] | None = None

    def log(self, key: str, **values: object) -> None:
        """Add a translated `points.log.<key>` line to the points log."""
        lines = cast("dict[str, str]", _.t["points"]["log"])
        self._log.print(lines[key].format(**values))

    def gain(self, login: str, points: int, reason: str) -> None:
        self._gains[login] = {"points": points, "reason": reason, "at": datetime.now().astimezone().isoformat()}
        self.refresh()

    def clear(self) -> None:
        """Forget the last gains on an account change; balances are cleared by the service."""
        self._gains.clear()
        self._ids.clear()
        self.refresh()

    def get_state(self) -> dict[str, Any]:
        tw = self._twitch
        idle = tw.idle_watch
        by_login = {c.login: c for c in tw.channels.values()}
        # the channel the second watch slot watches (idle side mode); the main list shows the drop watch
        side = idle.side_channel
        history = idle.history
        own_history = history.account is not None and history.account == tw.logged_in_user_id()
        channels = []
        for login in tw.settings.idle_channels:
            channel = by_login.get(login)
            if channel is not None:
                self._ids[login] = channel.id
            channel_id = self._ids.get(login)
            # the idle loop's own pick, still watched (main or second slot)
            watching = channel is not None and idle.idle_watched(channel.id) is not None
            balance = idle.balances.get(channel_id) if channel_id is not None else None
            stored = False
            if balance is None and own_history:
                # until a channel is read, its last stored balance; shown only, bets and priority use idle.balances
                balance = history.last_balance(login)
                stored = balance is not None
            channels.append({
                "login": login,
                "name": channel.name if channel is not None else login,
                "live": channel is not None and channel.online,
                "balance": balance,
                "stored": stored,
                "last_gain": self._gains.get(login),
                # a side label only on the watched row, so the two flags never disagree
                "side": watching and side is not None and side.login == login,
                "watching": watching,
            })
        # why the second slot watches nothing: listed channels per reason key, None while it watches
        return {"paused": idle.points_paused, "active": idle.active, "channels": channels, "side_idle": idle.side_idle}

    def get_initial(self) -> dict[str, Any]:
        history = self._twitch.idle_watch.history
        self._history_sent = (history.revision, time.monotonic())
        return {**self.get_state(), "log": self._log.get_history(), "history": history.state(), "bets": self._bets()}

    def _bets(self) -> list[dict[str, Any]]:
        tw = self._twitch
        return tw.idle_watch.bet_log.entries(tw.logged_in_user_id())

    def refresh_bets(self) -> None:
        """Broadcast `points_bets`, the whole bet list of the logged-in account (empty while logged out)."""
        asyncio.create_task(self._broadcaster.emit("points_bets", {"bets": self._bets()}))

    def bet_changed(self, record: dict[str, Any]) -> None:
        """Broadcast `points_bet`, one new or changed bet record (BetLog records carry no account id)."""
        asyncio.create_task(self._broadcaster.emit("points_bet", {"bet": record}))

    def refresh(self) -> None:
        """Broadcast `points_update` when the state differs from the last one sent."""
        state = self.get_state()
        if state != self._sent:
            self._sent = state
            asyncio.create_task(self._broadcaster.emit("points_update", state))

    def refresh_history(self, *, force: bool = False) -> None:
        """Broadcast `points_history` when it changed and the last one is a minute old (or force)."""
        history = self._twitch.idle_watch.history
        now = time.monotonic()
        sent = self._history_sent
        if sent is not None and (sent[0] == history.revision or (not force and now - sent[1] < HISTORY_EMIT_SECONDS)):
            return
        self._history_sent = (history.revision, now)
        asyncio.create_task(self._broadcaster.emit("points_history", history.state()))

    def paused_changed(self, paused: bool) -> None:
        self.log("paused" if paused else "resumed")
        asyncio.create_task(self._broadcaster.emit("points_paused_update", {"paused": paused}))
        self.refresh()
