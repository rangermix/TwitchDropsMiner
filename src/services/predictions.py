"""Channel points predictions of idle watching: the outcome strategy, the stake and one bet per event."""

from __future__ import annotations

import asyncio
import logging
import math
import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from src.config import GQL_OPERATIONS
from src.exceptions import GQLException
from src.services.points_common import NOT_SENT, error_code, forget, remember
from src.utils import task_wrapper


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.config import JsonType
    from src.core.client import Twitch
    from src.models.channel import Channel
    from src.services.idle_watch import IdleWatchService


logger = logging.getLogger("TwitchDrops")

# Twitch takes 10..250000 points per prediction
MIN_BET = 10
NOT_ALLOWED = "not allowed now"
# smart: a user split of the two outcomes with the most users within this many percentage points bets high_odds
SMART_GAP = 20


class PredictionStrategy:
    """Pick an outcome from a prediction's outcomes; ties keep the first outcome."""

    @staticmethod
    def _count(outcome: JsonType, key: str) -> int:
        value = outcome.get(key)
        return value if type(value) is int and value > 0 else 0

    @classmethod
    def choose(cls, strategy: str, outcomes: list[JsonType], fixed: int = 1) -> int | None:
        """Index of the outcome to bet on, None with fewer than two outcomes.

        fixed: the outcome number `fixed` (1-based, in the order Twitch sends them), None when
        there are fewer.

        most_voted: most users. favourite: most points placed. high_odds: fewest points (the largest payout
        per point). smart: of the two outcomes with the most users (a tie keeps the earlier one), the one
        with fewer points (a tie keeps the earlier one) when their user split is within SMART_GAP
        percentage points (no users counts as an even split), otherwise most_voted.
        """
        if len(outcomes) < 2:
            return None
        users = [cls._count(o, "total_users") for o in outcomes]
        points = [cls._count(o, "total_points") for o in outcomes]
        indexes = range(len(outcomes))
        if strategy == "fixed":
            return fixed - 1 if fixed <= len(outcomes) else None
        if strategy == "smart":
            # stable sort: a tie keeps the earlier outcome
            first, second = sorted(indexes, key=lambda i: -users[i])[:2]
            pair = users[first] + users[second]
            gap = abs(users[first] - users[second]) * 100 / pair if pair else 0
            if gap <= SMART_GAP:
                # high odds within the close pair only, in outcome order so a points tie keeps the earlier
                return min(sorted((first, second)), key=points.__getitem__)
            strategy = "most_voted"
        if strategy == "favourite":
            return max(indexes, key=points.__getitem__)
        if strategy == "high_odds":
            return min(indexes, key=points.__getitem__)
        return max(indexes, key=users.__getitem__)

    @classmethod
    def pool(cls, outcomes: list[JsonType]) -> int:
        """All points placed on the outcomes."""
        return sum(cls._count(o, "total_points") for o in outcomes)

    @classmethod
    def odds(cls, outcomes: list[JsonType], index: int, stake: int = 0) -> float | None:
        """Payout per point of the outcome at index once stake joins it: (all points + stake) over (its points + stake).

        The stake counts because a bet lowers its own payout: in a small pool it can halve it. Without a
        stake, an outcome without points is infinite when others have points and unknown when none has.
        """
        total = cls.pool(outcomes) + stake
        own = cls._count(outcomes[index], "total_points") + stake
        if own:
            return total / own
        return math.inf if total else None

    @staticmethod
    def amount(balance: int, percent: int, maximum: int) -> int:
        """The stake: percent of the balance, rounded down, at most maximum and never above the balance."""
        return max(min(balance * percent // 100, maximum, balance), 0)


class Predictions:
    """Bet once per prediction event on live listed channels, at the time `prediction_timing` sets.

    The timer is armed on the first ACTIVE update with the timing settings of that moment; a later
    settings change does not move an armed timer. The bet uses the outcomes seen last.

    Events come from the `predictions-channel-v1` topic; `predictions-user-v1` reports bets the account
    made (`prediction-made`, also from a browser: no bet from TDM then) and the results of TDM's bets.
    An event is handled once: when its timer fires while the loop runs, when it ends (not ACTIVE), or when
    the account bet on it. A timer that fires while the loop is down (a reload) leaves the event open.
    An update without a usable window is skipped, not handled (logged once, and only while
    predictions may act). Every check runs again when the timer fires: the loop runs, points are not
    paused, mining time, the channel is listed, live and not one drops can use, predictions are on,
    the event is still ACTIVE and not bet on, and 10 <= amount <= min(prediction_max_points, balance).
    """

    def __init__(
        self,
        twitch: Twitch,
        service: IdleWatchService,
        send: Callable[..., Awaitable[tuple[JsonType | None, str | None]]],
    ) -> None:
        self._twitch = twitch
        self._service = service
        self._send = send
        # event id -> (channel, the latest event object) of open events seen while the loop runs
        self._latest: dict[str, tuple[Channel, JsonType]] = {}
        self._timers: dict[str, asyncio.Task[None]] = {}
        # events that are handled (bet, skipped, ended, or bet on by the account): never bet on again
        self._handled: dict[str, object] = {}
        # open events logged once as having no usable window; a later update with one still gets its timer
        self._no_window: dict[str, None] = {}
        # ids of bets sent while running, until their result: they keep the result topic (the bet log
        # gates the results)
        self._placed: dict[str, None] = {}

    def clear(self) -> None:
        """Drop the open events and their timers when the loop stops; handled ids stay."""
        for task in self._timers.values():
            task.cancel()
        self._timers.clear()
        self._latest.clear()
        self._no_window.clear()

    @property
    def open_bets(self) -> bool:
        """A bet was sent and no result came yet (a refused bet included: Twitch may still report one),
        or the bet log holds a pending bet of the account (sent before a restart).

        Kept until its result, an account change or a restart, so the result topic can stay
        subscribed with predictions off everywhere; one topic, within most_topics()."""
        return bool(self._placed) or self._service.bet_log.has_pending(self._twitch.logged_in_user_id())

    def reset(self) -> None:
        """Forget everything on an account change."""
        self.clear()
        self._handled.clear()
        self._placed.clear()

    @task_wrapper
    async def process_event(self, channel_id: int, message: JsonType) -> None:
        """Handle `event-created` / `event-updated` of a channel's predictions topic.

        Shape: {"type": "event-updated", "data": {"event": {"id", "status", "title", "created_at",
        "prediction_window_seconds", "outcomes": [{"id", "title", "total_users", "total_points"}]}}}
        """
        if not isinstance(message, dict) or message.get("type") not in ("event-created", "event-updated"):
            return
        data = message.get("data")
        event = data.get("event") if isinstance(data, dict) else None
        event_id = event.get("id") if isinstance(event, dict) else None
        if not isinstance(event, dict) or not isinstance(event_id, str) or not event_id:
            return
        if event.get("status") != "ACTIVE":
            # locked, resolved or canceled: no bet any more, also not after a late ACTIVE; checked before
            # listed(), which is None for a moment after a channel reload
            self._handle(event_id)
            return
        if self._service.bet_log.has(event_id):
            # bet on before a restart (_handled is empty then); one that still waits to be sent stays as it is
            if event_id not in self._handled:
                self._handle(event_id)
            return
        channel = self._service.listed(str(channel_id))
        if channel is None:
            return
        if not self._service.active or event_id in self._handled:
            return
        self._latest[event_id] = (channel, event)
        if event_id in self._timers:
            return
        st = self._twitch.settings
        delay = self._delay(event, st.prediction_timing, st.prediction_delay_seconds, st.prediction_timer_percent)
        if delay is None:
            # not handled: a later update can still bring a usable window
            if event_id not in self._no_window and self._service.may_act(channel, "predictions_enabled"):
                remember(self._no_window, event_id)
                self._skip(channel, event, "no usable window")
            return
        self._timers[event_id] = asyncio.create_task(self._fire(event_id, delay))

    def _handle(self, event_id: str) -> None:
        """Mark an event handled: its timer is cancelled and it never gets a bet."""
        remember(self._handled, event_id)
        if (task := self._timers.pop(event_id, None)) is not None:
            task.cancel()
        self._latest.pop(event_id, None)
        self._no_window.pop(event_id, None)

    def _skip(self, channel: Channel, event: JsonType, why: str) -> None:
        logger.info("No bet on %s (%s)", channel.name, why)
        self._twitch.gui.points.log("bet_skipped", channel=channel.name, title=self._title(event))

    @staticmethod
    def _title(event: JsonType) -> str:
        title = event.get("title")
        return title if isinstance(title, str) else ""

    @staticmethod
    def _delay(event: JsonType, timing: str, seconds: int, percent: int) -> float | None:
        """Seconds until the bet is due; None for a malformed event.

        Offset from the event's start: before_close window - seconds, after_open seconds, percent
        window * percent / 100. Never later than 1 second before the window ends, never in the past.
        """
        window = event.get("prediction_window_seconds")
        created = event.get("created_at")
        if type(window) is not int or window <= 0 or not isinstance(created, str):
            return None
        try:
            start = datetime.fromisoformat(created)
        except ValueError:
            return None
        if start.tzinfo is None:
            return None
        if timing == "after_open":
            offset = seconds
        elif timing == "percent":
            offset = window * percent / 100
        else:
            offset = window - seconds
        remaining = (start - datetime.now(UTC)).total_seconds() + min(offset, window - 1)
        return max(remaining, 0.0)

    async def _fire(self, event_id: str, delay: float) -> None:
        await asyncio.sleep(delay)
        self._timers.pop(event_id, None)
        if not self._service.active:
            # due while the loop is down for a reload: the event stays open, so its next update arms it again
            logger.info("Bet on prediction %s waits: idle watching is reloading", event_id)
            return
        await self.bet(event_id)

    def _refusal(self, channel: Channel, event: JsonType) -> tuple[str, int, int, float] | str:
        """(outcome id, outcome index, amount, odds after the stake) of the bet to place, or why there is none."""
        tw = self._twitch
        if not self._service.may_act(channel, "predictions_enabled"):
            return NOT_ALLOWED
        if event.get("status") != "ACTIVE":
            return "not active"
        balance = self._service.balances.get(channel.id)
        if balance is None:
            return "balance unknown"
        st = tw.settings
        if balance < st.prediction_min_balance:
            return "balance below minimum"
        amount = PredictionStrategy.amount(balance, st.prediction_percent, st.prediction_max_points)
        if amount < MIN_BET:
            return "stake below 10 points"
        outcomes = event.get("outcomes")
        if not isinstance(outcomes, list) or not all(isinstance(o, dict) for o in outcomes):
            return "no outcomes"
        if sum(PredictionStrategy._count(o, "total_users") for o in outcomes) < st.prediction_min_voters:
            return "too few voters"
        index = PredictionStrategy.choose(st.prediction_strategy, outcomes, st.prediction_fixed_option)
        if index is None:
            if st.prediction_strategy == "fixed" and len(outcomes) >= 2:
                return f"option {st.prediction_fixed_option} not offered"
            return "fewer than two outcomes"
        outcome_id = outcomes[index].get("id")
        if not isinstance(outcome_id, str) or not outcome_id:
            return "no outcome id"
        if st.prediction_max_pool_percent:
            # a stake large against the outcome's pool lowers its own payout the most (see docs/usage.md)
            cap = PredictionStrategy._count(outcomes[index], "total_points") * st.prediction_max_pool_percent // 100
            amount = min(amount, cap)
            if amount < MIN_BET:
                return "stake above the pool share"
        odds = PredictionStrategy.odds(outcomes, index, amount)
        assert odds is not None  # a stake of at least MIN_BET always gives odds
        if st.prediction_min_odds > 1.0 and odds < st.prediction_min_odds:
            return "odds below minimum"
        return outcome_id, index, amount, odds

    async def bet(self, event_id: str) -> None:
        """Place the one bet of an event, or log why not; the event is handled either way."""
        # the timer fired: its event is not kept after this, whatever happens
        entry = self._latest.pop(event_id, None)
        bet_log = self._service.bet_log
        if entry is None or event_id in self._handled or bet_log.has(event_id):
            return
        channel, event = entry
        title = self._title(event)
        # used up before sending: a bet is never sent twice, also not after an unknown outcome
        attempt = object()
        remember(self._handled, event_id, attempt)
        choice = self._refusal(channel, event)
        if choice == NOT_ALLOWED:
            # paused, option off, offline, a drop channel...: not a skipped bet, like the no-window path
            logger.info("No bet on %s (%s)", channel.name, choice)
            return
        if isinstance(choice, str):
            self._skip(channel, event, choice)
            return
        outcome_id, index, amount, odds = choice
        user_id = self._twitch.logged_in_user_id()
        if user_id is None:
            # a bet log record belongs to an account
            logger.info("No bet on %s (not logged in)", channel.name)
            return
        outcome = event["outcomes"][index].get("title")
        outcome = outcome if isinstance(outcome, str) else outcome_id
        # on disk before sending, like a watch streak share: a restart never bets on the event again, and
        # whatever the reply says, a prediction-result that comes is logged
        record = bet_log.sending(
            event_id=event_id, user_id=user_id, channel_id=channel.id, login=channel.login, channel=channel.name,
            title=title, outcome=outcome, stake=amount, odds=odds,
        )
        if record is None:
            logger.warning("No bet on %s: it could not be recorded in the bet log", channel.name)
            self._twitch.gui.points.log("bet_not_recorded", channel=channel.name, title=title)
            return
        remember(self._placed, event_id)
        self._twitch.gui.points.bet_changed(record)
        op = GQL_OPERATIONS["MakePrediction"].with_variables({"input": {
            "eventID": event_id, "outcomeID": outcome_id, "points": amount,
            "transactionID": secrets.token_hex(16),
        }})
        before = self._service.balances[channel.id]
        # sent once: it spends points
        response, code = await self._send(op, lambda: (
            # handled anew while it waited: the event ended, or the account bet on it itself
            self._handled.get(event_id) is attempt and self._service.may_act(channel, "predictions_enabled")
        ))
        if code == NOT_SENT:
            # Twitch never saw it: its record goes, and a later update of the event may still bet; not when it
            # ended, the account bet on it itself, or another login took the event over
            self._placed.pop(event_id, None)
            self._changed(bet_log.withdrawn(event_id))
            forget(self._handled, event_id, attempt)
            return
        if response is not None:
            code = error_code(response, "makePrediction")
            unknown = code is not None and code.lower() == "unknown"
        else:
            unknown = code != GQLException.__name__
        if unknown:
            # The bet may have been placed: no answer (a timeout, a lost connection, an unconfirmed HTTP
            # reply), GQLServerError (an unreadable reply, a top-level server-side error such as "service
            # timeout", or one without a readable message) or a reply without a result or a named error.
            # Only a named error or a plain GQLException is Twitch's refusal (see GQLClient._refusal).
            self._spent(channel, before, amount)
            logger.warning("Bet of %d points on %s may have been placed (%s)", amount, channel.name, code)
            self._twitch.gui.points.log("bet_unknown", points=amount, channel=channel.name, title=title)
            return
        if code is None:
            self._spent(channel, before, amount)
            self._changed(bet_log.confirmed(event_id))
            # odds after the stake and the pool before it, so the server log alone shows what each bet risked
            logger.info(
                "Bet %d points on %s at odds %.2f (pool %d)",
                amount, channel.name, odds, PredictionStrategy.pool(event["outcomes"]),
            )
            self._twitch.gui.points.log("bet_placed", points=amount, outcome=outcome, channel=channel.name, title=title)
            return
        self._changed(bet_log.refused(event_id))
        logger.warning("Bet on %s was not accepted (%s)", channel.name, code)
        self._twitch.gui.points.log("bet_failed", channel=channel.name, code=code)

    def _changed(self, record: dict[str, Any] | None) -> None:
        if record is not None:
            self._twitch.gui.points.bet_changed(record)

    def _spent(self, channel: Channel, before: int, amount: int) -> None:
        """Count a bet's points as spent, so the next bet does not stake them again before Twitch sends a balance."""
        balances = self._service.balances
        # a balance that came meanwhile may hold the bet already; none is left after an account change
        if channel.id in balances:
            balances[channel.id] = min(balances[channel.id], before - amount)
            self._service.bets += 1
            self._service.last_bet[channel.id] = self._service.bets

    @task_wrapper
    async def process_result(self, user_id: int, message: JsonType) -> None:
        """Mark an event the account bet on as handled, and log the result of a bet this service placed.

        Shapes: {"type": "prediction-made", "data": {"prediction": {"event_id", ...}}} and
        {"type": "prediction-result", "data": {"prediction": {"event_id", "result":
        {"type": "WIN" | "LOSE" | "REFUND", "points_won": int | null}}}}
        """
        kind = message.get("type") if isinstance(message, dict) else None
        data = message.get("data") if isinstance(message, dict) else None
        prediction = data.get("prediction") if isinstance(data, dict) else None
        event_id = prediction.get("event_id") if isinstance(prediction, dict) else None
        if not isinstance(prediction, dict) or not isinstance(event_id, str) or not event_id:
            return
        if kind == "prediction-made":
            # the account bet on it (in a browser, or TDM itself): TDM never bets on it again
            if event_id not in self._handled:
                logger.debug("Prediction %s already bet on", event_id)
            self._handle(event_id)
            return
        result = prediction.get("result") if kind == "prediction-result" else None
        if not isinstance(result, dict):
            return
        kind, won = result.get("type"), result.get("points_won")
        if kind not in ("WIN", "LOSE", "REFUND") or (kind == "WIN" and type(won) is not int):
            return
        # the bet log, not _placed, decides: a result after a restart counts, and only once
        record = self._service.bet_log.ended(event_id, user_id, kind, won if type(won) is int else 0)
        if record is None:
            return
        self._placed.pop(event_id, None)
        name, title, stake = record["channel"], record["title"], record["stake"]
        if kind == "WIN":
            self._twitch.gui.points.log("bet_won", points=won, channel=name, title=title)
        elif kind == "LOSE":
            self._twitch.gui.points.log("bet_lost", channel=name, title=title)
        else:
            self._twitch.gui.points.log("bet_refunded", channel=name, title=title)
        self._service.history.bet(record["channel_id"], record["login"], kind, record["points_won"], stake)
        # at once: a result in the bet log should rarely be missing from the saved counters
        self._service.save_history()
        logger.info("Prediction on %s ended: %s (stake %d, won %d)", name, kind, stake, won if kind == "WIN" else 0)
        self._changed(record)
