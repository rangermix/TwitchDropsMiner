"""Opt-in predictions for one confirmed idle watch, adapted from Rotograph's #241."""

from __future__ import annotations

import asyncio
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from time import time
from typing import TYPE_CHECKING

from src.config import GQL_OPERATIONS, WebsocketTopic
from src.config.settings import PredictionPolicy


if TYPE_CHECKING:
    from src.config import JsonType
    from src.core.client import Twitch
    from src.services.idle_events import IdleEvents
    from src.services.idle_watch import IdleChannel
    from src.websocket.websocket import Websocket


@dataclass
class Prediction:
    event_id: str
    opened: float
    closes: float
    outcomes: dict[str, int]
    updated: float | None
    stopped: asyncio.Event = field(default_factory=asyncio.Event)

    @classmethod
    def parse(cls, event: JsonType, metric: str) -> Prediction | None:
        """Reject incomplete or ambiguous input before scheduling a decision."""
        try:
            event_id = event["id"]
            created = datetime.fromisoformat(event["created_at"])
            window = event["prediction_window_seconds"]
            rows = event["outcomes"]
            if (created.tzinfo is None or type(window) is not int or not 1 <= window <= 1800
                    or not isinstance(rows, list) or not 2 <= len(rows) <= 10):
                return None
            opened = created.timestamp()
            updated = None
            if event.get("updated_at") is not None:
                stamp = datetime.fromisoformat(event["updated_at"])
                if stamp.tzinfo is None or stamp < created:
                    return None
                updated = stamp.timestamp()
            outcomes = {}
            for row in rows:
                key, votes = row["id"], row[metric]
                if (not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key)
                        or key in outcomes or type(votes) is not int or votes < 0):
                    return None
                outcomes[key] = votes
            return cls(event_id, opened, opened + window, outcomes, updated)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return None

    def winner(self) -> str | None:
        """Skip tied or empty polls instead of spending on an arbitrary outcome."""
        highest = max(self.outcomes.values())
        winners = [key for key, votes in self.outcomes.items() if votes == highest]
        return winners[0] if len(winners) == 1 else None


class Predictions:
    """Require uninterrupted coverage of the public event and the account's own bets."""

    def __init__(self, twitch: Twitch, events: IdleEvents) -> None:
        self._twitch = twitch
        self._events = events
        self._pending: Prediction | None = None
        self._since = time()

    def cancel(self) -> None:
        """No replay of older events after a pause, account change or connection gap."""
        self._since = time()
        if self._pending:
            self._pending.stopped.set()
            self._pending = None

    def policy(self, user_id: int) -> JsonType | None:
        try:
            policy = PredictionPolicy.validate(getattr(self._twitch.settings, "predictions", None))
        except ValueError:
            return None
        return policy if policy["enabled"] and policy["user_id"] == user_id else None

    def _coverage(
        self, channel_id: int, user_id: int, opened: float, decision: asyncio.Task | None = None,
    ) -> dict[str, tuple[Websocket, str]] | None:
        # A late acknowledgment may look old after a clock correction. Require the
        # exact same confirmed subscriptions throughout the entire voting window.
        coverage = {}
        for name in (
            WebsocketTopic.as_str("User", "Predictions", user_id),
            WebsocketTopic.as_str("Channel", "Predictions", channel_id),
        ):
            for ws in self._twitch.websocket.websockets:
                confirmed = ws.subscription(name)
                if confirmed is None or confirmed[0] > opened:
                    continue
                if decision is not None and ws.has_pending_message(name, excluding=decision):
                    return None
                coverage[name] = (ws, confirmed[1])
                break
            else:
                return None
        return coverage

    async def process_account(self, user_id: int, message: JsonType) -> None:
        if user_id != self._events.user_id:
            return
        if not isinstance(message, dict) or message.get("type") not in ("prediction-made", "prediction-result"):
            self.cancel()
            return
        # If the account event arrives before event-created, reject that late creation too.
        self._since = time()
        data = message.get("data")
        bet = data.get("prediction") if isinstance(data, dict) else None
        event_id = bet.get("event_id") if isinstance(bet, dict) else None
        if (not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", event_id)
                or self._pending and event_id == self._pending.event_id):
            self.cancel()

    async def process_event(self, channel_id: int, message: JsonType) -> None:
        """The creation callback owns the timer. IdleEvents cancels and drains it."""
        channel, user_id = self._events.channel, self._events.user_id
        if channel is None or channel.id != channel_id or user_id is None:
            return
        if not isinstance(message, dict) or message.get("type") not in ("event-created", "event-updated"):
            self.cancel()
            return
        policy = self.policy(user_id)
        data = message.get("data")
        event = data.get("event") if isinstance(data, dict) else None
        if not policy or not isinstance(event, dict):
            self.cancel()
            return
        event_id = event.get("id")
        if (not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", event_id)
                or str(event.get("channel_id", channel_id)) != str(channel_id)):
            self.cancel()
            return
        current = self._pending
        if event.get("status") != "ACTIVE":
            self.cancel()
            return
        updated = Prediction.parse(event, PredictionPolicy.STRATEGIES[policy["strategy"]])
        if updated is None:
            self.cancel()
            return
        if current and current.event_id == event_id:
            if (current.opened != updated.opened or current.closes != updated.closes
                    or current.outcomes.keys() != updated.outcomes.keys()):
                self.cancel()
            elif message["type"] == "event-updated":
                # Replayed creations and older snapshots must not reverse a newer vote.
                if current.updated is not None:
                    if updated.updated is None:
                        self.cancel()
                        return
                    if updated.updated < current.updated:
                        return
                current.outcomes = updated.outcomes
                current.updated = updated.updated
            return
        if (message["type"] != "event-created" or not self._since < updated.opened <= time()
                or not self._events.may_act(channel, "predictions_enabled")):
            return
        coverage = self._coverage(channel_id, user_id, updated.opened)
        if coverage is None:
            return
        self.cancel()
        self._pending = updated
        try:
            delay = updated.closes - time() - 6
            if delay > 0:
                try:
                    await asyncio.wait_for(updated.stopped.wait(), timeout=delay)
                    return
                except TimeoutError:
                    pass
            await self._decide(channel, user_id, policy, updated, coverage)
        finally:
            if self._pending is updated:
                self.cancel()

    async def _decide(
        self, channel: IdleChannel, user_id: int, policy: JsonType, event: Prediction,
        coverage: dict[str, tuple[Websocket, str]],
    ) -> None:
        # The decision lives in the creation callback. Every other received frame
        # must finish first, including callbacks not yet run by the event loop.
        decision = asyncio.current_task()
        assert decision is not None

        def current() -> bool:
            now = time()
            return (
                self._pending is event and self._events.user_id == user_id
                and event.opened <= now and 1 < event.closes - now <= 7
                and self._events.may_act(channel, "predictions_enabled")
                and self.policy(user_id) == policy
                and self._coverage(channel.id, user_id, event.opened, decision) == coverage
            )

        if not current():
            return
        response = await self._events.send(
            GQL_OPERATIONS["ChannelPointsContext"].with_variables({"channelLogin": channel.login}), current,
        )
        if not current() or not response:
            return
        try:
            answered = response["data"]["community"]["channel"]
            if answered["id"] != str(channel.id) or response.get("errors"):
                return
            balance = answered["self"]["communityPoints"]["balance"]
        except (KeyError, TypeError):
            return
        if type(balance) is not int or balance < 0:
            return
        points = min(balance * policy["percent"] // 100, policy["maximum"])
        choice = event.winner()
        if not choice or points < PredictionPolicy.MINIMUM:
            return
        # The reservation survives errors, including a lost reply or an interrupted process.
        if not await self._events.ledger.reserve("prediction", user_id, event.event_id):
            return
        operation = GQL_OPERATIONS["MakePrediction"].with_variables({"input": {
            "eventID": event.event_id, "outcomeID": choice, "points": points,
            "transactionID": secrets.token_hex(16),
        }})
        await self._events.send(operation, lambda: current() and event.winner() == choice)
