"""Bounded connection setup for concurrently starting local SQLite processes."""

from __future__ import annotations

import sqlite3
import time


def enable_wal(connection: sqlite3.Connection) -> None:
    """Retry only journal-mode lock contention, never application transactions.

    SQLite can return SQLITE_BUSY immediately when two new connections switch a
    rollback-journal database to WAL, despite their connection busy timeouts.
    """
    deadline = time.monotonic() + 10
    while True:
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            if (
                getattr(exc, "sqlite_errorcode", 0) & 0xFF
            ) not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)
