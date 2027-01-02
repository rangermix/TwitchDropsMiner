"""
drop_history.py — Claimed drop history with CSV/JSON export.

Usage:
    from src.drop_history import DropHistory

    history = DropHistory(data_dir)          # loads drop_history.json
    history.record(drop, campaign)           # after confirmation, before notifications
    history.to_csv()                         # returns CSV string
    history.get_entries(game="Valorant")     # filtered entries list
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
from contextlib import suppress
from datetime import UTC, datetime
from itertools import chain, count
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict


if TYPE_CHECKING:
    from src.models.campaign import DropsCampaign
    from src.models.drop import TimedDrop

logger = logging.getLogger("TwitchDrops.drop_history")

# Name of the persistent history file stored inside the data directory
HISTORY_FILENAME = "drop_history.json"

# Increment this if the file schema ever changes so old files can be migrated
HISTORY_VERSION = 1


class HistoryEntry(TypedDict):
    id: str              # Twitch drop ID — used as the deduplication key
    claimed_at: str      # ISO-8601 timestamp, always UTC
    game: str
    campaign: str
    drop_name: str
    benefits: list[str]  # human-readable reward names
    required_minutes: int
    campaign_id: str


class DropHistory:
    """
    Manages ``data/drop_history.json``.

    File format::

        {
            "version": 1,
            "entries": [ <HistoryEntry>, ... ]   # oldest first, newest last
        }

    All writes go through a .tmp file that is atomically renamed, so a
    crash mid-write cannot corrupt the history.
    """

    def __init__(self, data_dir: Path) -> None:
        self._path = data_dir / HISTORY_FILENAME
        self._entries: list[HistoryEntry] = []
        self._dirty = False
        self._save_disabled = False
        self._load()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def record(
        self, drop: TimedDrop, campaign: DropsCampaign, entry_id: str | None = None
    ) -> bool:
        """
        Persist a claimed drop to history.
        Record confirmed claims before awaiting dashboard or provider notifications.
        Return whether the entry is saved. A duplicate retries a previous failed disk write.
        """
        drop_id: str = entry_id or drop.id

        # Skip if this drop was already recorded (e.g. restart replaying events)
        if any(e["id"] == drop_id for e in self._entries):
            logger.debug(f"Drop {drop_id} already in history, skipping.")
            if self._dirty:
                self._dirty = not self._save(self._entries)
            return not self._dirty

        # Collect reward names; fall back gracefully if the API shape differs
        benefits: list[str] = []
        try:
            benefits = [b.name for b in drop.benefits if b.name]
        except Exception:
            try:
                # rewards_text() returns a single formatted string — wrap in a list
                benefits = [drop.rewards_text()]
            except Exception:
                benefits = []

        entry: HistoryEntry = {
            "id": drop_id,
            "claimed_at": datetime.now(UTC).isoformat(),
            "game": campaign.game.name,
            "campaign": campaign.name,
            # Prefer the structured .name attribute; fall back to rewards_text()
            "drop_name": drop.name if hasattr(drop, "name") else drop.rewards_text(),
            "benefits": benefits,
            "required_minutes": drop.required_minutes,
            "campaign_id": campaign.id,
        }

        # A single entry the loader rejects would quarantine the entire file on restart.
        if not self._valid_entry(entry):
            logger.warning("Cannot record claim with invalid history fields.")
            return False
        self._entries.append(entry)
        self._dirty = not self._save(self._entries)
        if not self._dirty:
            logger.info(f"Recorded drop: {entry['game']} — {entry['drop_name']}")
        return not self._dirty

    def get_entries(
        self,
        game: str | None = None,
        campaign_id: str | None = None,
        since: datetime | None = None,
        limit: int | None = None,
    ) -> list[HistoryEntry]:
        """
        Return history entries with optional filtering.
        Results are sorted newest-first (reverse insertion order).

        Args:
            game:        Case-insensitive game name filter.
            campaign_id: Exact campaign ID filter.
            since:       Only entries claimed on or after this UTC datetime.
            limit:       Maximum number of entries to return.
        """
        # Reverse so the caller always gets the most recent entries first
        result = list(reversed(self._entries))

        if game:
            result = [e for e in result if e["game"].lower() == game.lower()]
        if campaign_id:
            result = [e for e in result if e["campaign_id"] == campaign_id]
        if since:
            if since.tzinfo is None:
                since = since.replace(tzinfo=UTC)
            result = [e for e in result if datetime.fromisoformat(e["claimed_at"]) >= since]
        if limit is not None:
            result = result[:limit]

        return result

    def to_csv(
        self,
        game: str | None = None,
        since: datetime | None = None,
    ) -> str:
        """
        Generate a CSV string from all (or filtered) history entries.
        Returns a string ready to be sent as an HTTP response or written to disk.
        The output is encoded with a UTF-8 BOM when sent via the export endpoint
        so that Excel opens it without a manual encoding step.
        """
        entries = self.get_entries(game=game, since=since)

        output = io.StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)

        # Column headers — keep in sync with the row below
        writer.writerow([
            "claimed_at",
            "game",
            "campaign",
            "drop_name",
            "benefits",
            "required_minutes",
            "drop_id",
            "campaign_id",
        ])

        for e in entries:
            writer.writerow([
                e["claimed_at"],
                e["game"],
                e["campaign"],
                e["drop_name"],
                "; ".join(e["benefits"]),   # multiple rewards joined with semicolons
                e["required_minutes"],
                e["id"],
                e["campaign_id"],
            ])

        return output.getvalue()

    @property
    def total_count(self) -> int:
        """Total number of recorded drops (no filters applied)."""
        return len(self._entries)

    def stats_by_game(self) -> dict[str, int]:
        """Return {game_name: drop_count}, sorted by count descending."""
        counts: dict[str, int] = {}
        for e in self._entries:
            counts[e["game"]] = counts.get(e["game"], 0) + 1
        return dict(sorted(counts.items(), key=lambda x: x[1], reverse=True))

    def stats_by_month(self) -> dict[str, int]:
        """Return {YYYY-MM: drop_count}, sorted chronologically."""
        counts: dict[str, int] = {}
        for e in self._entries:
            # Slice the ISO-8601 string to get just the year-month portion
            month = e["claimed_at"][:7]   # e.g. "2026-08"
            counts[month] = counts.get(month, 0) + 1
        return dict(sorted(counts.items()))

    def clear(self) -> bool:
        """Clear history after committing the empty list to disk."""
        if not self._save([]):
            return False
        self._entries.clear()
        self._dirty = False
        logger.warning("Drop history cleared.")
        return True

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load(self) -> None:
        """Read history from disk, retaining any file that cannot be loaded."""
        try:
            try:
                self._path.lstat()
            except FileNotFoundError:
                logger.debug("No drop history file, starting fresh.")
                return

            with self._path.open("r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if (not isinstance(data, dict) or type(data.get("version")) is not int
                    or data["version"] != HISTORY_VERSION):
                raise ValueError("Unknown drop history format")
            entries = data.get("entries")
            if not isinstance(entries, list):
                raise ValueError("Invalid drop history entries")
            for entry in entries:
                # Older v1 writers could save null drop or reward names from Twitch.
                if isinstance(entry, dict):
                    if "drop_name" in entry and entry["drop_name"] is None:
                        entry["drop_name"] = ""
                    names = entry.get("benefits")
                    if isinstance(names, list) and None in names:
                        entry["benefits"] = [name for name in names if name is not None]
                if not self._valid_entry(entry):
                    raise ValueError("Invalid drop history entry")
        except (ValueError, RecursionError):
            self._quarantine()
        except OSError as exc:
            self._disable_saving(exc)
        else:
            self._entries = entries
            logger.debug("Loaded %d history entries.", len(entries))

    @staticmethod
    def _valid_entry(entry: object) -> bool:
        if not isinstance(entry, dict) or entry.keys() != HistoryEntry.__required_keys__:
            return False
        benefits = entry["benefits"]
        if type(entry["required_minutes"]) is not int or not isinstance(benefits, list):
            return False
        text_fields = ("id", "claimed_at", "game", "campaign", "drop_name", "campaign_id")
        fields = (entry[field] for field in text_fields)
        try:
            for value in chain(fields, benefits):
                if not isinstance(value, str):
                    return False
                value.encode("utf-8")
            return datetime.fromisoformat(entry["claimed_at"]).tzinfo is not None
        except ValueError:
            return False

    def _quarantine(self) -> None:
        """Move the unusable file to a new backup path in the same directory."""
        try:
            for index in count():
                suffix = f".bad.{index}" if index else ".bad"
                backup = self._path.with_name(self._path.name + suffix)
                try:
                    # Reserve the name without replacing an existing backup.
                    with backup.open("xb"):
                        pass
                except FileExistsError:
                    continue
                break
            try:
                self._path.replace(backup)
            except OSError:
                with suppress(OSError):
                    backup.unlink()
                raise
        except OSError as exc:
            self._disable_saving(exc)
        else:
            logger.warning("Moved unusable drop history to %s.", backup.name)

    def _disable_saving(self, error: OSError) -> None:
        self._save_disabled = True
        logger.warning("Drop history left untouched (%s). Saving is disabled until restart.", error)

    def _save(self, entries: list[HistoryEntry]) -> bool:
        """
        Write the current state to disk atomically.
        Writes to a .tmp file first, then renames it over the real file.
        This ensures the history file is never left in a half-written state
        even if the process is killed during the write.
        """
        if self._save_disabled:
            return False
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(
                    {"version": HISTORY_VERSION, "entries": entries},
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
                f.flush()
                os.fsync(f.fileno())
            # Atomic rename — on POSIX this is guaranteed by the OS
            tmp.replace(self._path)
            return True
        except OSError as exc:
            logger.error(f"Failed to save drop history: {exc}")
            return False
