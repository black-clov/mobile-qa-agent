"""SQLite storage for the dashboard: projects, APKs, test cases, suites, runs."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, package TEXT DEFAULT '', description TEXT DEFAULT '',
  docs TEXT DEFAULT '', created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS apks (
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  filename TEXT NOT NULL, path TEXT NOT NULL, package TEXT DEFAULT '', version_name TEXT DEFAULT '',
  version_code TEXT DEFAULT '', min_sdk TEXT DEFAULT '', size INTEGER DEFAULT 0, notes TEXT DEFAULT '',
  uploaded_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  title TEXT NOT NULL, preconditions TEXT DEFAULT '', steps TEXT NOT NULL, expected TEXT DEFAULT '',
  priority TEXT DEFAULT 'medium', tags TEXT DEFAULT '', max_steps INTEGER DEFAULT 25,
  clear_data INTEGER DEFAULT 0, notes TEXT DEFAULT '', position INTEGER DEFAULT 0, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS suites (
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name TEXT NOT NULL, description TEXT DEFAULT '', created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS suite_cases (
  suite_id INTEGER NOT NULL REFERENCES suites(id) ON DELETE CASCADE,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  position INTEGER NOT NULL, PRIMARY KEY (suite_id, case_id)
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  suite_id INTEGER, case_id INTEGER, apk_id INTEGER, label TEXT DEFAULT '',
  device_mode TEXT DEFAULT 'local', max_minutes INTEGER DEFAULT 15, use_replay INTEGER DEFAULT 1,
  status TEXT DEFAULT 'queued', created_at REAL NOT NULL, started_at REAL, finished_at REAL,
  total INTEGER DEFAULT 0, passed INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0,
  error TEXT DEFAULT '', state_json TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS run_items (
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE, position INTEGER NOT NULL,
  case_id INTEGER, title TEXT, status TEXT, verdict TEXT DEFAULT '', run_dir TEXT DEFAULT '',
  steps INTEGER DEFAULT 0, duration_s REAL DEFAULT 0, cost_usd REAL DEFAULT 0,
  PRIMARY KEY (run_id, position)
);
"""


class DB:
    """Tiny thread-safe wrapper around one SQLite connection (the dashboard is single-user)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        # Runs that were active when the server stopped can never finish.
        self.conn.execute("UPDATE runs SET status='error', error='Dashboard stopped during the run', "
                          "finished_at=? WHERE status IN ('queued','running')", (time.time(),))
        self.conn.commit()

    def all(self, sql: str, args: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, tuple(args)).fetchall()]

    def one(self, sql: str, args: Iterable[Any] = ()) -> Optional[dict]:
        with self._lock:
            r = self.conn.execute(sql, tuple(args)).fetchone()
            return dict(r) if r else None

    def exec(self, sql: str, args: Iterable[Any] = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, tuple(args))
            self.conn.commit()
            return cur.lastrowid

    def insert(self, table: str, **values: Any) -> int:
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        return self.exec(f"INSERT INTO {table} ({cols}) VALUES ({marks})", values.values())

    def update(self, table: str, row_id: int, **values: Any) -> None:
        if values:
            sets = ", ".join(f"{k}=?" for k in values)
            self.exec(f"UPDATE {table} SET {sets} WHERE id=?", [*values.values(), row_id])

    # -- convenience ------------------------------------------------------------
    def suite_cases(self, suite_id: int) -> list[dict]:
        return self.all("SELECT c.* FROM suite_cases sc JOIN cases c ON c.id = sc.case_id "
                        "WHERE sc.suite_id=? ORDER BY sc.position", (suite_id,))

    def set_suite_cases(self, suite_id: int, case_ids: list[int]) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM suite_cases WHERE suite_id=?", (suite_id,))
            self.conn.executemany("INSERT INTO suite_cases (suite_id, case_id, position) VALUES (?, ?, ?)",
                                  [(suite_id, cid, i) for i, cid in enumerate(dict.fromkeys(case_ids))])
            self.conn.commit()

    def save_run_state(self, run_id: int, state: dict) -> None:
        self.update("runs", run_id, state_json=json.dumps(state))
