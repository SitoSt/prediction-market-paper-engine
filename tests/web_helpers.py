"""Shared builders for web tests: a real paper database written through the engine's own migrations."""

from prediction_engine.storage.database import Database

RUN = "run-1"
STARTED = "2026-10-11T10:00:00+00:00"


def make_database(tmp_path, name="paper.db") -> Database:
    database = Database.open(tmp_path / name)
    database.connection.execute(
        "INSERT INTO runs(run_id, strategy, strategy_version, started_at, bankroll, status, metrics_json, created_at) "
        "VALUES (?, 'complete_set', '1', ?, '100', 'running', '{}', ?)",
        (RUN, STARTED, STARTED),
    )
    return database


def insert_decision(database, intent_id, *, allowed=False, reason="insufficient_edge", at="2026-10-11T10:01:00+00:00"):
    database.connection.execute(
        "INSERT INTO risk_decisions(run_id, intent_id, market_id, allowed, reason_code, tripped_by, evaluated_at, detail, decision_json) "
        "VALUES (?, ?, 'm1', ?, ?, NULL, ?, NULL, '{}')",
        (RUN, intent_id, int(allowed), reason, at),
    )


def insert_fill(database, fill_id, *, price="0.40", at="2026-10-11T10:02:00+00:00"):
    database.connection.execute(
        "INSERT OR IGNORE INTO intents(intent_id, run_id, market_id, token_id, decision_at, intent_json) "
        "VALUES (?, ?, 'm1', 't1', ?, '{}')",
        (f"i-{fill_id}", RUN, at),
    )
    database.connection.execute(
        "INSERT INTO fills(fill_id, run_id, intent_id, market_id, token_id, filled_at, quantity, price, fee, fill_json) "
        "VALUES (?, ?, ?, 'm1', 't1', ?, '5', ?, '0.01', '{}')",
        (fill_id, RUN, f"i-{fill_id}", at, price),
    )


def insert_portfolio(database, *, cash="100", updated_at=STARTED):
    database.connection.execute(
        "INSERT INTO portfolio(run_id, cash, reserved, eur_per_quote, conversion_at, updated_at) "
        "VALUES (?, ?, '0', NULL, NULL, ?)",
        (RUN, cash, updated_at),
    )


def insert_position(database, *, quantity="5", updated_at=STARTED):
    database.connection.execute(
        "INSERT INTO positions(run_id, market_id, token_id, outcome, quantity, cost_basis, realized_pnl, updated_at) "
        "VALUES (?, 'm1', 't1', 'YES', ?, '2.0', NULL, ?)",
        (RUN, quantity, updated_at),
    )
