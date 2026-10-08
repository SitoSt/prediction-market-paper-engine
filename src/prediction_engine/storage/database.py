"""SQLite connection lifecycle, schema migration, and durable snapshots."""

from __future__ import annotations

import sqlite3
from pathlib import Path


SCHEMA_VERSION = 1


_V1_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    strategy TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    bankroll TEXT NOT NULL,
    status TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    stop_reason TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE markets (
    market_id TEXT PRIMARY KEY,
    market_json TEXT NOT NULL,
    status TEXT NOT NULL,
    opens_at TEXT,
    closes_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX markets_status_time_idx ON markets(status, updated_at);
CREATE TABLE raw_events (
    event_row_id INTEGER PRIMARY KEY,
    event_id TEXT,
    event_type TEXT NOT NULL,
    raw_payload_json TEXT NOT NULL,
    provider_timestamp TEXT NOT NULL,
    received_timestamp TEXT NOT NULL,
    source TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    provider_sequence INTEGER,
    inserted_at TEXT NOT NULL,
    UNIQUE(source, event_id)
);
CREATE INDEX raw_events_type_time_idx ON raw_events(event_type, provider_timestamp);
CREATE INDEX raw_events_provider_sequence_idx ON raw_events(source, provider_sequence, provider_timestamp);
CREATE INDEX raw_events_replay_idx ON raw_events(provider_timestamp, provider_sequence, received_timestamp, event_row_id);
CREATE TABLE book_snapshots (
    snapshot_id INTEGER PRIMARY KEY,
    market_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    provider_timestamp TEXT NOT NULL,
    received_timestamp TEXT NOT NULL,
    book_json TEXT NOT NULL,
    source_event_id TEXT
);
CREATE INDEX book_snapshots_market_time_idx ON book_snapshots(market_id, provider_timestamp);
CREATE INDEX book_snapshots_token_sequence_idx ON book_snapshots(token_id, sequence);
CREATE TABLE book_deltas (
    delta_id INTEGER PRIMARY KEY,
    market_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    provider_timestamp TEXT NOT NULL,
    received_timestamp TEXT NOT NULL,
    delta_json TEXT NOT NULL,
    source_event_id TEXT
);
CREATE INDEX book_deltas_market_time_idx ON book_deltas(market_id, provider_timestamp);
CREATE INDEX book_deltas_token_sequence_idx ON book_deltas(token_id, sequence);
CREATE TABLE reference_prices (
    reference_id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    provider TEXT NOT NULL,
    value_kind TEXT NOT NULL,
    price TEXT NOT NULL,
    provider_timestamp TEXT NOT NULL,
    received_timestamp TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);
CREATE INDEX reference_prices_symbol_time_idx ON reference_prices(symbol, provider_timestamp);
CREATE TABLE opportunities (
    opportunity_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    market_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    opportunity_json TEXT NOT NULL
);
CREATE INDEX opportunities_run_time_idx ON opportunities(run_id, observed_at);
CREATE INDEX opportunities_market_time_idx ON opportunities(market_id, observed_at);
CREATE TABLE intents (
    intent_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    market_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    decision_at TEXT NOT NULL,
    intent_json TEXT NOT NULL
);
CREATE INDEX intents_run_time_idx ON intents(run_id, decision_at);
CREATE INDEX intents_market_time_idx ON intents(market_id, decision_at);
CREATE TABLE fills (
    fill_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    intent_id TEXT NOT NULL REFERENCES intents(intent_id),
    market_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    filled_at TEXT NOT NULL,
    quantity TEXT NOT NULL,
    price TEXT NOT NULL,
    fee TEXT NOT NULL,
    fill_json TEXT NOT NULL
);
CREATE INDEX fills_run_time_idx ON fills(run_id, filled_at);
CREATE INDEX fills_market_time_idx ON fills(market_id, filled_at);
CREATE TABLE positions (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    market_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    quantity TEXT NOT NULL,
    cost_basis TEXT NOT NULL,
    realized_pnl TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(run_id, market_id, token_id)
);
CREATE INDEX positions_market_time_idx ON positions(market_id, updated_at);
CREATE TABLE metrics (
    metric_id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    recorded_at TEXT NOT NULL,
    metric_name TEXT NOT NULL,
    metric_value TEXT,
    metadata_json TEXT NOT NULL
);
CREATE INDEX metrics_run_time_idx ON metrics(run_id, recorded_at);
"""


class Database:
    """A SQLite database whose migrations are applied before it is returned."""

    def __init__(self, path: Path, connection: sqlite3.Connection):
        self.path = path
        self.connection = connection

    @classmethod
    def open(cls, path: str | Path) -> "Database":
        database_path = Path(path)
        database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(database_path, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = FULL")
        database = cls(database_path, connection)
        database._migrate()
        return database

    def _migrate(self) -> None:
        has_migrations = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        if not has_migrations:
            self.connection.executescript(
                "BEGIN IMMEDIATE;\n"
                + _V1_SCHEMA
                + "INSERT INTO schema_migrations(version, applied_at) VALUES (1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));\nCOMMIT;"
            )
            return
        current = self.connection.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
        if current > SCHEMA_VERSION:
            raise RuntimeError(f"database schema {current} is newer than supported schema {SCHEMA_VERSION}")
        if current < 1:
            raise RuntimeError("database has an incomplete migration history")

    @property
    def schema_version(self) -> int:
        return self.connection.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]

    def table_names(self) -> set[str]:
        return {row[0] for row in self.connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    def checkpoint(self) -> None:
        self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def backup(self, destination: str | Path) -> Path:
        target_path = Path(destination)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        self.checkpoint()
        target = sqlite3.connect(target_path)
        try:
            self.connection.backup(target)
        finally:
            target.close()
        return target_path

    def close(self) -> None:
        self.connection.close()
