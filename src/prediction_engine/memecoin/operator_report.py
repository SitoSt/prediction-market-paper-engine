"""Basic operator status (plan C): read-only view of one run. The real evaluation (bootstrap, shadows) is plan D."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal

from prediction_engine.storage import Database

from .operator_storage import OperatorStore

NOTE = ("paper only; counts and balances, not an evaluation: no strategy is selected as best, and nothing recorded "
        "before the v2 cut is evidence")


def latest_run_id(database: Database) -> str | None:
    row = database.connection.execute(
        "SELECT run_id FROM operator_runs ORDER BY started_at DESC, run_id DESC LIMIT 1").fetchone()
    return None if row is None else row["run_id"]


def build_operator_status(database: Database, run_id: str | None, now: datetime) -> dict:
    store = OperatorStore(database)
    run_id = run_id or latest_run_id(database)
    run = store.run(run_id) if run_id is not None else None
    if run is None:
        return {"error": f"unknown operator run: {run_id}"}
    portfolios = [{key: row[key] for key in ("strategy", "capital_sol", "cash_sol", "locked_sol", "equity_sol",
                                             "halted", "halted_at", "open_positions", "updated_at")}
                  for row in store.portfolios(run_id)]
    for portfolio in portfolios:
        portfolio["halted"] = bool(portfolio["halted"])
    positions = [{key: value for key, value in row.items() if key != "run_id"} for row in store.positions(run_id)]
    signals: dict[str, Counter] = defaultdict(Counter)
    for row in store.signals(run_id):
        signals[row["strategy"]][row["outcome"]] += 1
    trades: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    rows = database.connection.execute(
        "SELECT strategy, side, status, reason FROM operator_trades WHERE run_id = ? ORDER BY row_id", (run_id,))
    for row in rows:
        trades[row["strategy"]][f"{row['side']}_{row['status']}"][row["reason"] or "none"] += 1
    no_trade = next((p for p in portfolios if p["strategy"] == "no_trade"), None)
    intact = None if no_trade is None else (
        Decimal(no_trade["cash_sol"]) == Decimal(no_trade["capital_sol"]) and "no_trade" not in trades)
    return {
        "run_id": run.run_id, "status": run.status, "stop_reason": run.stop_reason,
        "started_at": run.started_at.isoformat(), "strategies": list(run.strategies),
        "heartbeat_at": None if run.heartbeat_at is None else run.heartbeat_at.isoformat(),
        "heartbeat_age_seconds": None if run.heartbeat_at is None else round((now - run.heartbeat_at).total_seconds()),
        "last_event_at": None if run.last_event_at is None else run.last_event_at.isoformat(),
        "portfolios": portfolios, "positions": positions,
        "signals": {name: dict(sorted(counts.items())) for name, counts in sorted(signals.items())},
        "trades": {name: {kind: dict(sorted(reasons.items())) for kind, reasons in sorted(kinds.items())}
                   for name, kinds in sorted(trades.items())},
        "checks": {"no_trade_intact": intact,
                   "unverified_closes": sum(k.get("sell_filled", Counter())["unverified_close"] for k in trades.values())},
        "note": NOTE,
    }
