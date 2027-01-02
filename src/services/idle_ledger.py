"""Reserve an idle account action before sending it, even across restarts."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from pathlib import Path


logger = logging.getLogger("TwitchDrops")


class IdleLedger:
    """One durable reservation per (action, account, event). Never store raw identifiers."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()

    async def reserve(self, kind: str, user_id: int, event_id: str) -> bool:
        """Commit before dispatch. An unknown outcome must never authorize another send."""
        key = hashlib.sha256(f"{kind}:{user_id}:{event_id}".encode()).digest()
        # A second event must not see a new database before its table exists.
        async with self._lock:
            writer = asyncio.create_task(asyncio.to_thread(self._reserve, key))
            # A worker thread cannot be cancelled. Drain it before closing the idle session.
            interrupted = False
            while not writer.done():
                try:
                    await asyncio.shield(writer)
                except asyncio.CancelledError:
                    interrupted = True
            if interrupted:
                raise asyncio.CancelledError
            return writer.result()

    def _reserve(self, key: bytes) -> bool:
        try:
            if self.path.is_symlink():
                raise OSError("Invalid ledger path")
            new = not self.path.exists()
            with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
                db.execute("PRAGMA synchronous = FULL")
                if new:
                    # A damaged existing file must not turn into an empty history.
                    db.execute("CREATE TABLE IF NOT EXISTS attempts (key BLOB PRIMARY KEY) WITHOUT ROWID")
                return db.execute(
                    "INSERT INTO attempts VALUES (?) ON CONFLICT(key) DO NOTHING", (key,),
                ).rowcount == 1
        except (OSError, sqlite3.Error):
            logger.warning("Cannot reserve idle action. Check the data directory and idle-actions.sqlite3.")
            return False
