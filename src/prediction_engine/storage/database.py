"""SQLite connection lifecycle, schema migration, and durable snapshots."""

from __future__ import annotations

import sqlite3
import hashlib
import json
from pathlib import Path


SCHEMA_VERSION = 9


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

    @classmethod
    def open_readonly(cls, path: str | Path) -> Database:
        """Open an existing, current-schema database without ever writing to it (replay sources)."""
        database_path = Path(path)
        if not database_path.exists():
            raise FileNotFoundError(f"no paper database at {database_path}")
        connection = sqlite3.connect(f"file:{database_path.resolve().as_posix()}?mode=ro", uri=True, isolation_level=None)
        connection.row_factory = sqlite3.Row
        database = cls(database_path, connection)
        try:
            version = database.schema_version
        except sqlite3.DatabaseError as exc:
            connection.close()
            raise RuntimeError(f"{database_path} is not a paper database: {exc}") from exc
        if version != SCHEMA_VERSION:
            connection.close()
            raise RuntimeError(f"database schema {version} differs from supported schema {SCHEMA_VERSION}; open it with `record` first")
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
        current = self.connection.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
        if current > SCHEMA_VERSION:
            raise RuntimeError(f"database schema {current} is newer than supported schema {SCHEMA_VERSION}")
        if current < 1:
            raise RuntimeError("database has an incomplete migration history")
        if current == 1:
            self._migrate_v2()
            current = 2
        if current == 2:
            self._migrate_v3()
            current = 3
        if current == 3:
            self._migrate_v4()
            current = 4
        if current == 4:
            self._migrate_v5()
            current = 5
        if current == 5:
            self._migrate_v6()
            current = 6
        if current == 6:
            self._migrate_v7()
            current = 7
        if current == 7:
            self._migrate_v8()
            current = 8
        if current == 8:
            self._migrate_v9()
        self._complete_v9()

    def _migrate_v2(self) -> None:
        """Give every historical raw event the same identity used by new appends."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute("ALTER TABLE raw_events ADD COLUMN dedupe_key TEXT")
            rows = self.connection.execute("SELECT * FROM raw_events ORDER BY event_row_id").fetchall()
            used_keys: set[str] = set()
            for row in rows:
                key = event_dedupe_key(
                    event_id=row["event_id"], event_type=row["event_type"], raw_payload=json.loads(row["raw_payload_json"]),
                    provider_timestamp=row["provider_timestamp"], source=row["source"],
                    schema_version=row["schema_version"], sequence=row["provider_sequence"],
                )
                # V1 permitted duplicate NULL event IDs. Preserve old rows rather than deleting audit data;
                # only their later duplicates receive a legacy suffix and cannot be retroactively coalesced.
                if key in used_keys:
                    key = f"{key}:legacy-row:{row['event_row_id']}"
                used_keys.add(key)
                self.connection.execute("UPDATE raw_events SET dedupe_key = ? WHERE event_row_id = ?", (key, row["event_row_id"]))
            self.connection.execute("CREATE UNIQUE INDEX raw_events_dedupe_key_idx ON raw_events(dedupe_key)")
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (2, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _migrate_v3(self) -> None:
        """Persist every risk decision so reports can count rejections by reason."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """CREATE TABLE risk_decisions (
                    decision_id INTEGER PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    intent_id TEXT NOT NULL,
                    market_id TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    reason_code TEXT,
                    tripped_by TEXT,
                    evaluated_at TEXT NOT NULL,
                    detail TEXT,
                    decision_json TEXT NOT NULL
                )"""
            )
            self.connection.execute("CREATE INDEX risk_decisions_run_time_idx ON risk_decisions(run_id, evaluated_at)")
            self.connection.execute("CREATE INDEX risk_decisions_reason_idx ON risk_decisions(reason_code)")
            self.connection.execute("CREATE INDEX risk_decisions_intent_idx ON risk_decisions(intent_id)")
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (3, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _migrate_v4(self) -> None:
        """Scope opportunity, intent, and fill identity to the run.

        Deterministic strategy ids intentionally repeat across runs (identical
        inputs must produce identical outputs for replay), so global primary
        keys silently dropped a second run's rows through the ON CONFLICT
        guards. Uniqueness becomes ``(run_id, id)``; the fills FK follows the
        intents table into the composite key. Table rebuild is required
        because SQLite cannot alter a primary key in place.
        """
        # SQLite's documented rebuild recipe: disable FK enforcement for the
        # schema swap (PRAGMA is a no-op inside a transaction) so the legacy
        # parent/child drops cannot queue deferred violations; the copied data
        # keeps every (run_id, id) relationship consistent by construction.
        self.connection.execute("PRAGMA foreign_keys = OFF")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """CREATE TABLE intents_v4 (
                    intent_id TEXT NOT NULL,
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    market_id TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    decision_at TEXT NOT NULL,
                    intent_json TEXT NOT NULL,
                    PRIMARY KEY(run_id, intent_id)
                )"""
            )
            self.connection.execute("INSERT INTO intents_v4 SELECT * FROM intents")
            self.connection.execute("DROP TABLE intents")
            self.connection.execute("ALTER TABLE intents_v4 RENAME TO intents")
            self.connection.execute("CREATE INDEX intents_run_time_idx ON intents(run_id, decision_at)")
            self.connection.execute("CREATE INDEX intents_market_time_idx ON intents(market_id, decision_at)")
            self.connection.execute(
                """CREATE TABLE fills_v4 (
                    fill_id TEXT NOT NULL,
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    intent_id TEXT NOT NULL,
                    market_id TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    filled_at TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    price TEXT NOT NULL,
                    fee TEXT NOT NULL,
                    fill_json TEXT NOT NULL,
                    PRIMARY KEY(run_id, fill_id),
                    FOREIGN KEY(run_id, intent_id) REFERENCES intents(run_id, intent_id)
                )"""
            )
            self.connection.execute("INSERT INTO fills_v4 SELECT * FROM fills")
            self.connection.execute("DROP TABLE fills")
            self.connection.execute("ALTER TABLE fills_v4 RENAME TO fills")
            self.connection.execute("CREATE INDEX fills_run_time_idx ON fills(run_id, filled_at)")
            self.connection.execute("CREATE INDEX fills_market_time_idx ON fills(market_id, filled_at)")
            self.connection.execute(
                """CREATE TABLE opportunities_v4 (
                    opportunity_id TEXT NOT NULL,
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    market_id TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    opportunity_json TEXT NOT NULL,
                    PRIMARY KEY(run_id, opportunity_id)
                )"""
            )
            self.connection.execute("INSERT INTO opportunities_v4 SELECT * FROM opportunities")
            self.connection.execute("DROP TABLE opportunities")
            self.connection.execute("ALTER TABLE opportunities_v4 RENAME TO opportunities")
            self.connection.execute("CREATE INDEX opportunities_run_time_idx ON opportunities(run_id, observed_at)")
            self.connection.execute("CREATE INDEX opportunities_market_time_idx ON opportunities(market_id, observed_at)")
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (4, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        finally:
            self.connection.execute("PRAGMA foreign_keys = ON")

    def _migrate_v5(self) -> None:
        """Add paper-portfolio cash accounting and per-position exposure state.

        The portfolio row carries the run's native-quote cash, the reserved
        (exposed) capital recomputed from positions, and explicit EUR
        conversion metadata; positions gain exposure flags, potential loss, and
        mark-to-market fields. Purely additive column additions keep every
        existing run readable.
        """
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """CREATE TABLE portfolio (
                    run_id TEXT PRIMARY KEY REFERENCES runs(run_id),
                    cash TEXT NOT NULL,
                    reserved TEXT NOT NULL,
                    eur_per_quote TEXT,
                    conversion_at TEXT,
                    updated_at TEXT NOT NULL
                )"""
            )
            self.connection.execute("ALTER TABLE positions ADD COLUMN exposed INTEGER NOT NULL DEFAULT 0")
            self.connection.execute("ALTER TABLE positions ADD COLUMN potential_loss TEXT NOT NULL DEFAULT '0'")
            self.connection.execute("ALTER TABLE positions ADD COLUMN mark_price TEXT")
            self.connection.execute("ALTER TABLE positions ADD COLUMN marked_at TEXT")
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (5, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _migrate_v6(self) -> None:
        """Record which non-risk gate stopped an allowed decision (pair in flight, existing fills)."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute("ALTER TABLE risk_decisions ADD COLUMN blocked_by TEXT")
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (6, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _migrate_v7(self) -> None:
        """Meme coin research tables. `IF NOT EXISTS` keeps the step re-runnable (migration tests rewind history)."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS meme_snapshots (
                    snapshot_id INTEGER PRIMARY KEY,
                    network TEXT NOT NULL,
                    pool_address TEXT NOT NULL,
                    source TEXT NOT NULL,
                    received_timestamp TEXT NOT NULL,
                    raw_json TEXT NOT NULL
                )"""
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS meme_snapshots_time_idx ON meme_snapshots(received_timestamp, snapshot_id)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS meme_snapshots_pool_idx ON meme_snapshots(network, pool_address, received_timestamp)"
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS meme_trades (
                    row_id INTEGER PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    trade_id TEXT NOT NULL,
                    trade_json TEXT NOT NULL,
                    UNIQUE(run_id, trade_id)
                )"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS meme_judgments (
                    judgment_id INTEGER PRIMARY KEY,
                    snapshot_id INTEGER NOT NULL REFERENCES meme_snapshots(snapshot_id),
                    model TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    state_hash TEXT NOT NULL,
                    judgment_json TEXT NOT NULL,
                    computed_at TEXT NOT NULL
                )"""
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS meme_judgments_model_idx ON meme_judgments(model, model_version, snapshot_id)"
            )
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (7, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _migrate_v8(self) -> None:
        """Operator-v2 feed tables: universe photos, pins, watch state, coverage, API call counter. Re-runnable."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS universe_photos (
                    photo_id INTEGER PRIMARY KEY, taken_at TEXT NOT NULL, tokens_seen INTEGER NOT NULL,
                    tokens_passed INTEGER NOT NULL, rule_json TEXT NOT NULL)"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS universe_evaluations (
                    photo_id INTEGER NOT NULL REFERENCES universe_photos(photo_id), mint TEXT NOT NULL, symbol TEXT NOT NULL,
                    passed INTEGER NOT NULL, reasons_json TEXT NOT NULL, age_days REAL, liquidity_usd REAL, volume_24h_usd REAL,
                    holder_count INTEGER, mint_disabled INTEGER, freeze_disabled INTEGER, tags_json TEXT NOT NULL,
                    PRIMARY KEY (photo_id, mint))"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS universe_raw (
                    photo_id INTEGER NOT NULL REFERENCES universe_photos(photo_id), mint TEXT NOT NULL, raw_json TEXT NOT NULL,
                    PRIMARY KEY (photo_id, mint))"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS universe_pins (
                    mint TEXT PRIMARY KEY, network TEXT NOT NULL, pool_address TEXT NOT NULL, pinned_at TEXT NOT NULL,
                    photo_id INTEGER NOT NULL)"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS universe_pin_events (
                    event_id INTEGER PRIMARY KEY, mint TEXT NOT NULL, observed_at TEXT NOT NULL, event TEXT NOT NULL,
                    detail_json TEXT NOT NULL)"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS feed_watch_state (
                    network TEXT NOT NULL, pool_address TEXT NOT NULL, mint TEXT, last_attempt TEXT, last_seen TEXT,
                    consecutive_misses INTEGER NOT NULL DEFAULT 0, verify_state TEXT NOT NULL DEFAULT 'seen', verify_started TEXT,
                    dead_since TEXT, last_secondary TEXT, last_secondary_status TEXT, secondary_checks INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (network, pool_address))"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS feed_coverage (
                    day TEXT PRIMARY KEY, expected INTEGER NOT NULL, covered INTEGER NOT NULL, pools INTEGER NOT NULL,
                    computed_at TEXT NOT NULL)"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS api_call_counter (
                    month TEXT NOT NULL, provider TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (month, provider))"""
            )
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (8, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _migrate_v9(self) -> None:
        """Operator-v2 tables (plan C): runs, trades with plan and SOL rate, signals, portfolios, positions. Re-runnable."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS operator_runs (
                    run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, first_snapshot_id INTEGER NOT NULL,
                    settings_fingerprint TEXT NOT NULL, strategies_json TEXT NOT NULL, status TEXT NOT NULL,
                    heartbeat_at TEXT, last_event_at TEXT, stopped_at TEXT, stop_reason TEXT,
                    last_snapshot_id INTEGER)"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS operator_trades (
                    row_id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, strategy TEXT NOT NULL, trade_id TEXT NOT NULL,
                    position_id TEXT NOT NULL, side TEXT NOT NULL, status TEXT NOT NULL, reason TEXT, sol_usd TEXT,
                    plan_json TEXT, trade_json TEXT NOT NULL, UNIQUE (run_id, strategy, trade_id))"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS operator_signals (
                    run_id TEXT NOT NULL, signal_id TEXT NOT NULL, strategy TEXT NOT NULL, mint TEXT NOT NULL,
                    pool_address TEXT NOT NULL, slot INTEGER NOT NULL, decided_at TEXT NOT NULL, record_json TEXT NOT NULL,
                    outcome TEXT NOT NULL, position_id TEXT, buy_trade_id TEXT, executed_at TEXT,
                    PRIMARY KEY (run_id, signal_id))"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS operator_portfolios (
                    run_id TEXT NOT NULL, strategy TEXT NOT NULL, capital_sol TEXT NOT NULL, cash_sol TEXT NOT NULL,
                    locked_sol TEXT NOT NULL, equity_sol TEXT NOT NULL, halted INTEGER NOT NULL, halted_at TEXT,
                    open_positions INTEGER NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (run_id, strategy))"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS operator_positions (
                    run_id TEXT NOT NULL, strategy TEXT NOT NULL, position_id TEXT NOT NULL, network TEXT NOT NULL,
                    pool_address TEXT NOT NULL, opened_at TEXT NOT NULL, quantity TEXT NOT NULL,
                    entry_price_usd TEXT NOT NULL, exit_pending INTEGER NOT NULL, stuck INTEGER NOT NULL,
                    verify_state TEXT NOT NULL, verify_since TEXT, PRIMARY KEY (run_id, strategy, position_id))"""
            )
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (9, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _complete_v9(self) -> None:
        """`operator_runs.last_snapshot_id` was added to v9 after the first v9 databases existed: add it if missing."""
        columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(operator_runs)")}
        if columns and "last_snapshot_id" not in columns:
            self.connection.execute("ALTER TABLE operator_runs ADD COLUMN last_snapshot_id INTEGER")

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


def event_dedupe_key(
    *, event_id: str | None, event_type: str, raw_payload: dict, provider_timestamp: str,
    source: str, schema_version: str, sequence: int | None,
) -> str:
    """Return a stable identity for retry suppression without changing raw event content."""
    identity = {"source": source, "event_id": event_id} if event_id is not None else {
        "event_type": event_type, "raw_payload": raw_payload, "provider_timestamp": provider_timestamp,
        "source": source, "schema_version": schema_version, "sequence": sequence,
    }
    encoded = json.dumps(identity, separators=(",", ":"), sort_keys=True).encode()
    # Anonymous provider events with identical stable fields are indistinguishable and coalesce; the local
    # receive timestamp is deliberately excluded so a retried receipt is suppressed. SHA-256
    # collision risk is negligible but not mathematically zero; a provider event ID remains preferred.
    return hashlib.sha256(encoded).hexdigest()
