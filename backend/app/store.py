"""Append-only SQLite journal - the restart-safety mechanism.

Every state change the broker makes is staged as small entries and flushed
to this journal in one transaction per simulation step. On restart the
broker replays the journal and rebuilds its in-memory state (the same
"apply an entry" code path the live event loop uses - one implementation,
two directions).

Why a journal instead of periodic snapshots?
* appends are cheap: a full week of trace replay writes a few thousand rows
* "at most one step of loss" becomes "no loss": each committed step is durable
* it is the same mechanism we use to replay the CSV trace, which keeps the
  design small and the story simple

WAL mode makes the appends fast and crash-safe.
"""
from __future__ import annotations

import json
import os
import sqlite3


class JournalStore:
    """A thin wrapper over an append-only SQLite table."""

    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS journal (
                   id      INTEGER PRIMARY KEY AUTOINCREMENT,
                   t       REAL NOT NULL,
                   kind    TEXT NOT NULL,
                   payload TEXT NOT NULL
               )"""
        )
        self._conn.commit()

    def append(self, entries: list[dict]) -> None:
        """Persist one batch of entries atomically (one transaction)."""
        if not entries:
            return
        with self._conn:
            self._conn.executemany(
                "INSERT INTO journal (t, kind, payload) VALUES (?, ?, ?)",
                [(e["t"], e["kind"], json.dumps(e["payload"])) for e in entries],
            )

    def load_all(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT t, kind, payload FROM journal ORDER BY id"
        ).fetchall()
        return [{"t": t, "kind": kind, "payload": json.loads(payload)} for t, kind, payload in rows]

    def close(self) -> None:
        self._conn.close()
