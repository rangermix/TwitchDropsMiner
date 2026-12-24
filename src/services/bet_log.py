"""The bet log of idle watching: every prediction bet with its outcome, in data/bets.jsonl."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from tempfile import mkstemp
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


logger = logging.getLogger("TwitchDrops")

BET_LOG_DAYS = 90
# a bet without a result this long after it was placed no longer keeps the result topic
PENDING_SECONDS = 86400
# at most this many records go to the dashboard (about 150 KB)
BET_ENTRIES_SENT = 500
RESULTS = ("WIN", "LOSE", "REFUND")
# the fields of a "sending" line besides its type and event id, with their types
SENDING_FIELDS: dict[str, tuple[type, ...]] = {
    "user_id": (int,), "channel_id": (int,), "login": (str,), "channel": (str,), "title": (str,),
    "outcome": (str,), "stake": (int,), "odds": (int, float, type(None)), "placed_at": (int, float),
}


def _typed(value: object, types: tuple[type, ...]) -> bool:
    # type(), not isinstance(): a bool is not a number here
    return type(value) in types


class BetLog:
    """One record per bet, appended to a JSON lines file before the bet is sent.

    Lines: {"type": "sending", "event_id", ...SENDING_FIELDS}, {"type": "placed" | "refused", "event_id"},
    {"type": "result", "event_id", "result", "points_won", "ended_at"}. Loading folds them per event id.
    A record is on disk before its bet is sent, so a restart never bets on an event twice. Records older
    than BET_LOG_DAYS are dropped. A file that cannot be read, or whose damaged copy cannot be kept as
    `<name>.bad`, is never written and refuses new records (no bet) for the run. A path of None keeps
    the records in memory (tests).
    """

    def __init__(self, path: Path | None, now: Callable[[], float] = time.time) -> None:
        self._path = path
        self._now = now
        # event id -> record, in the order the bets were sent
        self._records: dict[str, dict[str, Any]] = {}
        # the file could not be read or kept: it is never written this run
        self._broken = False
        # a write failed (an append may have left a partial line): the next write rewrites the whole file
        self._rewrite = False
        self._failed = False
        self._load()

    @staticmethod
    def _shown(record: dict[str, Any]) -> dict[str, Any]:
        """A copy for callers and the dashboard: without the account id."""
        return {k: v for k, v in record.items() if k != "user_id"}

    def has(self, event_id: str) -> bool:
        """Any record of the event, a refused one included."""
        return event_id in self._records

    def sending(
        self, *, event_id: str, user_id: int, channel_id: int, login: str, channel: str, title: str,
        outcome: str, stake: int, odds: float | None,
    ) -> dict[str, Any] | None:
        """Record a bet before it is sent; the record only when it is on disk, otherwise None (send no bet)."""
        if event_id in self._records or self._broken:
            return None
        record: dict[str, Any] = {
            "event_id": event_id, "user_id": user_id, "channel_id": channel_id, "login": login,
            "channel": channel, "title": title, "outcome": outcome, "stake": stake, "odds": odds,
            "status": "sending", "placed_at": self._now(),
            "result": None, "points_won": None, "net": None, "ended_at": None,
        }
        self._records[event_id] = record
        if not self._write(next(self._lines(record))):
            del self._records[event_id]
            return None
        return self._shown(record)

    def confirmed(self, event_id: str) -> dict[str, Any] | None:
        """Twitch accepted the bet; None for an unknown id."""
        return self._status(event_id, "placed")

    def refused(self, event_id: str) -> dict[str, Any] | None:
        """Twitch refused the bet; None for an unknown id."""
        return self._status(event_id, "refused")

    def withdrawn(self, event_id: str) -> dict[str, Any] | None:
        """Drop the record of a bet that was never sent; None for an unknown id.

        The copy it returns says "refused", which takes the bet off the dashboard.
        """
        record = self._records.pop(event_id, None)
        if record is None:
            return None
        self._write(None)
        return self._shown(record | {"status": "refused"})

    def _status(self, event_id: str, status: str) -> dict[str, Any] | None:
        record = self._records.get(event_id)
        if record is None:
            return None
        record["status"] = status
        # kept in memory when the write fails: the next write rewrites the file with it
        self._write({"type": status, "event_id": event_id})
        return self._shown(record)

    def ended(self, event_id: str, user_id: int, result: str, points_won: int) -> dict[str, Any] | None:
        """Record the result; None when the id is unknown, already ended or another account's bet."""
        record = self._records.get(event_id)
        if record is None or record["result"] is not None or record["user_id"] != user_id:
            return None
        self._end(record, result, points_won, self._now())
        self._write(self._result_line(record))
        return self._shown(record)

    @staticmethod
    def _end(record: dict[str, Any], result: str, points_won: int, ended_at: float) -> None:
        stake = record["stake"]
        net = {"WIN": points_won - stake, "LOSE": -stake}.get(result, 0)
        # a result shows Twitch took the bet, also after a refusal or an unknown reply
        record.update(status="placed", result=result, points_won=points_won, net=net, ended_at=ended_at)

    def has_pending(self, user_id: int | None) -> bool:
        """A bet of the account that is not refused, has no result and was placed under PENDING_SECONDS ago."""
        since = self._now() - PENDING_SECONDS
        return user_id is not None and any(
            r["user_id"] == user_id and r["status"] != "refused" and r["result"] is None and r["placed_at"] > since
            for r in self._records.values()
        )

    def entries(self, user_id: int | None) -> list[dict[str, Any]]:
        """The account's bets of the last BET_LOG_DAYS, newest first, at most BET_ENTRIES_SENT; refused ones hidden."""
        if user_id is None:
            return []
        since = self._now() - BET_LOG_DAYS * 86400
        records = [
            r for r in self._records.values()
            if r["user_id"] == user_id and r["status"] != "refused" and r["placed_at"] >= since
        ]
        records.sort(key=lambda r: r["placed_at"], reverse=True)
        return [self._shown(r) for r in records[:BET_ENTRIES_SENT]]

    @staticmethod
    def _result_line(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "result", "event_id": record["event_id"], "result": record["result"],
            "points_won": record["points_won"], "ended_at": record["ended_at"],
        }

    @classmethod
    def _lines(cls, record: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """The lines that load back into record."""
        yield {"type": "sending", "event_id": record["event_id"], **{k: record[k] for k in SENDING_FIELDS}}
        if record["status"] != "sending":
            yield {"type": record["status"], "event_id": record["event_id"]}
        if record["result"] is not None:
            yield cls._result_line(record)

    def _write(self, line: dict[str, Any] | None) -> bool:
        """Append line, or rewrite the file from memory (line None, or after a failed write); True when on disk."""
        if self._path is None:
            return True
        if self._broken:
            return False
        try:
            if line is None or self._rewrite:
                text = "".join(json.dumps(out) + "\n" for r in self._records.values() for out in self._lines(r))
                self._replace(self._path, text.encode())
            else:
                with open(self._path, "a", encoding="utf8") as file:
                    file.write(json.dumps(line) + "\n")
        except OSError as exc:
            self._rewrite = True
            # once per failing streak
            if not self._failed:
                logger.warning("Bet log could not be written (%s)", type(exc).__name__)
            self._failed = True
            return False
        self._rewrite = self._failed = False
        return True

    @staticmethod
    def _replace(path: Path, data: bytes) -> None:
        """Write path atomically: a temporary file next to it, then os.replace."""
        descriptor, name = mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            with os.fdopen(descriptor, "wb") as file:
                file.write(data)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)

    def _apply(self, line: object) -> bool:
        """Fold one parsed line into the records; False for an invalid line."""
        if not isinstance(line, dict):
            return False
        kind, event_id = line.get("type"), line.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            return False
        if kind == "sending":
            if not all(_typed(line.get(k, ...), types) for k, types in SENDING_FIELDS.items()):
                return False
            # a second sending line for a known id is ignored: the first one was sent
            self._records.setdefault(event_id, {
                "event_id": event_id, **{k: line[k] for k in SENDING_FIELDS}, "status": "sending",
                "result": None, "points_won": None, "net": None, "ended_at": None,
            })
            return True
        record = self._records.get(event_id)
        if record is None:
            return False
        if kind in ("placed", "refused"):
            record["status"] = kind
            return True
        if kind != "result":
            return False
        result, won, ended_at = line.get("result"), line.get("points_won"), line.get("ended_at")
        if (
            result not in RESULTS or type(won) is not int
            or not isinstance(ended_at, (int, float)) or isinstance(ended_at, bool)
        ):
            return False
        if record["result"] is None:
            self._end(record, result, won, ended_at)
        return True

    def _load(self) -> None:
        """Read the file line by line; repair it when lines are damaged, cut off or too old."""
        if self._path is None:
            return
        try:
            data = self._path.read_bytes()
        except FileNotFoundError:
            return
        except OSError as exc:
            self._broken = True
            # exception type only: the file is not echoed into the log
            logger.warning("Bet log unreadable (%s): no bet is placed until it can be read", type(exc).__name__)
            return
        lines = data.split(b"\n")
        # the part after the last newline: empty unless the last line was cut off
        cut = lines.pop()
        invalid: list[int] = []
        for index, raw in enumerate([*lines, cut] if cut else lines):
            if not raw.strip():
                continue  # a blank line holds no record
            try:
                valid = self._apply(json.loads(raw.decode("utf8")))
            except (UnicodeDecodeError, ValueError, RecursionError):
                valid = False
            if not valid:
                invalid.append(index)
        if invalid:
            logger.warning("Bet log: %d invalid lines skipped", len(invalid))
        since = self._now() - BET_LOG_DAYS * 86400
        old = [k for k, r in self._records.items() if r["placed_at"] < since]
        for event_id in old:
            del self._records[event_id]
        # only a part without a trailing newline is a cut-off write; an invalid complete line is damage, so the
        # original is kept before the rewrite
        if any(index < len(lines) for index in invalid):
            try:
                self._replace(self._path.with_name(self._path.name + ".bad"), data)
            except OSError as exc:
                self._broken = True
                logger.warning(
                    "Bet log damaged and no copy could be kept (%s): no bet is placed until it is fixed",
                    type(exc).__name__,
                )
                return
        if invalid or cut or old:
            self._write(None)
