"""Finished calls and today's spending, kept in one SQLite file so a restart loses neither."""

import json
import sqlite3
import threading
import time
from datetime import date

KEEP_S = 24 * 3600
RECENT_S = 3600  # A call lost longer ago than this is too old to ring anyone about.


class Store:
    def __init__(self, path: str = ":memory:"):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.executescript(
            """
            PRAGMA secure_delete = ON;  -- or a deleted phone number stays in the file
            CREATE TABLE IF NOT EXISTS calls (
                id TEXT PRIMARY KEY, code TEXT NOT NULL, created REAL NOT NULL,
                kind TEXT, caller TEXT, request TEXT, view TEXT);
            CREATE TABLE IF NOT EXISTS spending (day TEXT PRIMARY KEY, usd REAL NOT NULL);
            """
        )

    def _run(self, sql: str, *values) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, values).fetchall()

    def started(self, call_id: str, code: str, kind: str, caller: str, request: str) -> None:
        self._run("DELETE FROM calls WHERE created < ?", time.time() - KEEP_S)
        self._run(
            "INSERT INTO calls (id, code, created, kind, caller, request) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            *(call_id, code, time.time(), kind, caller, request),
        )

    def finished(self, call_id: str, view: dict) -> None:
        """Keep what the live page shows, and forget the phone number and the request."""
        self._run(
            "UPDATE calls SET view = ?, caller = NULL, request = NULL WHERE id = ?",
            *(json.dumps(view), call_id),
        )

    def forget(self, call_id: str) -> None:
        self._run("DELETE FROM calls WHERE id = ?", call_id)

    def view(self, code: str) -> dict | None:
        rows = self._run(
            "SELECT view FROM calls WHERE code = ? AND created > ? AND view IS NOT NULL",
            *(code, time.time() - KEEP_S),
        )
        return json.loads(rows[0][0]) if rows else None

    def has_code(self, code: str) -> bool:
        return bool(self._run("SELECT 1 FROM calls WHERE code = ?", code))

    def unfinished(self) -> list[tuple[str, str, str, str, str]]:
        """Calls a restart cut short: id, code, kind, caller and request."""
        self._run("DELETE FROM calls WHERE view IS NULL AND created < ?", time.time() - RECENT_S)
        return self._run("SELECT id, code, kind, caller, request FROM calls WHERE view IS NULL")

    def spent(self, day: date) -> float:
        rows = self._run("SELECT usd FROM spending WHERE day = ?", day.isoformat())
        return rows[0][0] if rows else 0.0

    def save_spent(self, day: date, usd: float) -> None:
        self._run(
            "INSERT INTO spending VALUES (?, ?) ON CONFLICT (day) DO UPDATE SET usd = excluded.usd",
            *(day.isoformat(), usd),
        )
