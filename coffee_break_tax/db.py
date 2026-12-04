"""SQLite results store. One row per API call in `calls`, one row per trial in `trials`."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    mode TEXT NOT NULL,              -- 'real', 'tiny' or 'mock'
    is_mock INTEGER NOT NULL,
    prefix_label TEXT,               -- 'full' or 'tiny'
    prefix_sha256 TEXT,
    price_snapshot_date TEXT,
    price_sources_json TEXT,
    config_json TEXT,
    budget_usd REAL,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS trials (
    trial_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    model TEXT NOT NULL,
    variant TEXT NOT NULL,
    gap_minutes REAL NOT NULL,
    repeat_index INTEGER NOT NULL,
    salt TEXT NOT NULL,
    status TEXT NOT NULL             -- 'complete', 'failed', 'aborted_budget'
);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    trial_id TEXT NOT NULL,
    model TEXT NOT NULL,
    model_id TEXT,
    variant TEXT NOT NULL,
    gap_minutes REAL NOT NULL,
    repeat_index INTEGER NOT NULL,
    call_kind TEXT NOT NULL,         -- 'write' (call 1), 'test' (call 2), 'ping'
    call_index INTEGER NOT NULL,     -- 1, 2, or 3+ for pings
    started_at TEXT NOT NULL,        -- wall clock UTC
    actual_gap_seconds REAL,         -- call 2 only: seconds since call 1 finished (experiment clock)
    cache_write_tokens INTEGER,
    cache_write_short_tokens INTEGER,
    cache_write_long_tokens INTEGER,
    cache_read_tokens INTEGER,
    uncached_input_tokens INTEGER,
    output_tokens INTEGER,
    thinking_tokens INTEGER,
    hit INTEGER,
    cost_usd REAL,
    price_snapshot_date TEXT,
    prefix_sha256 TEXT,
    salt TEXT,
    latency_s REAL,
    request_settings_json TEXT,
    raw_usage_json TEXT,
    warnings TEXT,
    error TEXT,
    is_mock INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_calls_run ON calls(run_id, model, variant, gap_minutes);
"""


class ResultsDB:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def insert(self, table: str, row: dict[str, Any]) -> None:
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        self.conn.execute(f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({marks})", list(row.values()))
        self.conn.commit()

    def update(self, table: str, key_col: str, key: str, values: dict[str, Any]) -> None:
        sets = ", ".join(f"{c} = ?" for c in values)
        self.conn.execute(f"UPDATE {table} SET {sets} WHERE {key_col} = ?", [*values.values(), key])
        self.conn.commit()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, list(params)))

    def latest_run_id(self) -> str | None:
        rows = self.query("SELECT run_id FROM runs ORDER BY started_at DESC LIMIT 1")
        return rows[0]["run_id"] if rows else None

    def close(self) -> None:
        self.conn.close()
