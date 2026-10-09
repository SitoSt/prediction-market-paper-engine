"""Aggregate one paper run (recorded or replayed) into an auditable report.

Money is in the venue's quote currency; ``eur_per_quote`` states the conversion
(parity is a paper assumption, not market data). The report separates REALIZED
PnL (payouts on confirmed resolution) from MARKED value (open positions at the
last stored mark, the best bid, i.e. liquidation value) and never selects a
best case: sensitivity rows are listed in the order requested.

Not recorded, so not reported: per-fill depth slippage and opportunity lifetime
(the ledger keeps neither). Sharpe is deliberately never computed; the report
states the sample size and flags it as insufficient instead.
"""

from __future__ import annotations

import json
import statistics
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from prediction_engine.storage import Database

ZERO = Decimal(0)
# Below these the evidence cannot support any go decision; the report says so.
MIN_FILLS = 30
MIN_DAYS = 3
MIN_MARKETS = 10


def _dec(value: object) -> Decimal:
    return Decimal(str(value))


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


@dataclass
class RunReport:
    run_id: str
    status: str
    stop_reason: str | None
    started_at: str
    ended_at: str | None
    sample: dict[str, Any]
    opportunities: dict[str, Any]
    decisions: dict[str, Any]
    execution: dict[str, Any]
    pnl: dict[str, Any]
    exposure: dict[str, Any]
    assumptions: list[str]
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SensitivityRow:
    latency_ms: int
    fills: int
    fees: str
    realized_pnl: str
    marked_pnl: str
    rejected_by_reason: dict[str, int]


def _one(connection, sql: str, params: tuple = ()) -> Any:
    return connection.execute(sql, params).fetchone()


def build_report(database: Database, run_id: str) -> RunReport:
    connection = database.connection
    run = _one(connection, "SELECT * FROM runs WHERE run_id = ?", (run_id,))
    if run is None:
        raise KeyError(f"unknown run: {run_id}")
    metrics = json.loads(run["metrics_json"] or "{}")
    portfolio = _one(connection, "SELECT * FROM portfolio WHERE run_id = ?", (run_id,))
    cash = _dec(portfolio["cash"]) if portfolio else ZERO
    reserved = _dec(portfolio["reserved"]) if portfolio else ZERO
    rate = _dec(portfolio["eur_per_quote"]) if portfolio and portfolio["eur_per_quote"] is not None else None
    bankroll = _dec(run["bankroll"])

    # ---- sample
    window_end = run["ended_at"] or "9999-12-31T00:00:00+00:00"
    events = _one(
        connection,
        """SELECT COUNT(*) AS n, MIN(received_timestamp) AS first, MAX(received_timestamp) AS last
           FROM raw_events WHERE received_timestamp >= ? AND received_timestamp <= ?""",
        (run["started_at"], window_end),
    )
    event_times = [row[0] for row in connection.execute(
        "SELECT received_timestamp FROM raw_events WHERE received_timestamp >= ? AND received_timestamp <= ?",
        (run["started_at"], window_end),
    )]
    days = sorted({datetime.fromisoformat(stamp).astimezone(UTC).date().isoformat() for stamp in event_times})
    fills_rows = connection.execute("SELECT * FROM fills WHERE run_id = ? ORDER BY filled_at, fill_id", (run_id,)).fetchall()
    markets_with_fills = {row["market_id"] for row in fills_rows}
    sample = {
        "raw_events": events["n"], "first_event_at": events["first"], "last_event_at": events["last"],
        "scope": "raw events of the whole database inside the run window (shared by runs in the same file)",
        "utc_days": days, "markets_traded": len(markets_with_fills), "fills": len(fills_rows),
    }

    # ---- opportunities
    opportunity_rows = [json.loads(row[0]) for row in connection.execute(
        "SELECT opportunity_json FROM opportunities WHERE run_id = ?", (run_id,))]
    intents = {row["intent_id"]: json.loads(row["intent_json"]) for row in connection.execute(
        "SELECT intent_id, intent_json FROM intents WHERE run_id = ?", (run_id,))}
    filled_qty: dict[str, Decimal] = {}
    for row in fills_rows:
        filled_qty[row["intent_id"]] = filled_qty.get(row["intent_id"], ZERO) + _dec(row["quantity"])
    executed_opportunities = {
        (intents[intent_id].get("risk_constraints") or {}).get("opportunity_id") for intent_id in filled_qty if intent_id in intents
    } - {None}
    edges = [_dec(item["net_edge"]) for item in opportunity_rows]
    opportunities = {
        "seen": len(opportunity_rows),
        "executed": len(executed_opportunities),
        "by_strategy": dict(Counter(item["strategy"] for item in opportunity_rows)),
        "net_edge": {
            "min": _text(min(edges)) if edges else None,
            "median": _text(statistics.median(edges)) if edges else None,
            "mean": _text(statistics.mean(edges)) if edges else None,
            "max": _text(max(edges)) if edges else None,
        },
    }

    # ---- decisions
    decisions = connection.execute(
        "SELECT allowed, reason_code, blocked_by FROM risk_decisions WHERE run_id = ?", (run_id,)).fetchall()
    rejected = Counter(row["reason_code"] for row in decisions if not row["allowed"])
    blocked = Counter(row["blocked_by"] for row in decisions if row["allowed"] and row["blocked_by"])
    decisions_summary = {
        "total": len(decisions),
        "allowed": sum(1 for row in decisions if row["allowed"]),
        "executed_or_attempted": len(intents),
        "rejected_by_reason": dict(sorted(rejected.items(), key=lambda item: str(item[0]))),
        "gated_by": dict(sorted(blocked.items())),
    }

    # ---- execution
    fees = sum((_dec(row["fee"]) for row in fills_rows), ZERO)
    notional = sum((_dec(row["quantity"]) * _dec(row["price"]) for row in fills_rows), ZERO)
    partial = sum(1 for intent_id, qty in filled_qty.items() if intent_id in intents and qty < _dec(intents[intent_id]["quantity"]))
    attempts_without_fill = sum(1 for intent_id in intents if intent_id not in filled_qty)
    execution = {
        "intents": len(intents),
        "intents_filled": len(filled_qty),
        "partial_fills": partial,
        "partial_fill_rate": _text(Decimal(partial) / Decimal(len(filled_qty))) if filled_qty else None,
        "attempts_without_fill": attempts_without_fill,
        "fills": len(fills_rows),
        "notional": _text(notional),
        "fees": _text(fees),
        "fee_to_notional": _text(fees / notional) if notional else None,
    }

    # ---- positions: realized vs marked
    positions = connection.execute("SELECT * FROM positions WHERE run_id = ?", (run_id,)).fetchall()
    realized = sum((_dec(row["realized_pnl"]) for row in positions if row["realized_pnl"] is not None), ZERO)
    open_positions = [row for row in positions if _dec(row["quantity"]) != 0]
    open_cost = ZERO
    marked_value = ZERO
    unmarked = 0
    by_market: dict[str, dict[str, Decimal]] = {}
    for row in open_positions:
        by_market.setdefault(row["market_id"], {})[row["token_id"]] = _dec(row["quantity"])
    for row in open_positions:
        quantity = _dec(row["quantity"])
        cost_basis = _dec(row["cost_basis"])
        open_cost += quantity * cost_basis
        legs = by_market[row["market_id"]]
        # Same view as the risk equity: the hedged part of a held set stays at cost (its edge is
        # realized only at resolution); only the naked excess is marked to the stored best bid.
        hedged = min(legs.values()) if len(legs) >= 2 else ZERO
        naked = quantity - hedged
        if row["mark_price"] is None:
            if naked > 0:
                unmarked += 1
            mark = cost_basis
        else:
            mark = _dec(row["mark_price"])
        marked_value += hedged * cost_basis + naked * mark
    one_leg_markets = sorted(
        market_id for market_id, legs in by_market.items()
        if len(legs) < 2
    )
    closed = [row for row in positions if _dec(row["quantity"]) == 0]
    first_fill: dict[tuple[str, str], str] = {}
    for row in fills_rows:
        first_fill.setdefault((row["market_id"], row["token_id"]), row["filled_at"])
    holdings = [
        (datetime.fromisoformat(row["updated_at"]) - datetime.fromisoformat(first_fill[(row["market_id"], row["token_id"])])).total_seconds()
        for row in closed if (row["market_id"], row["token_id"]) in first_fill
    ]
    pnl = {
        "bankroll": _text(bankroll),
        "cash": _text(cash),
        "realized_pnl": _text(realized),
        "open_cost": _text(open_cost),
        "open_marked_value": _text(marked_value),
        "unrealized_pnl_marked": _text(marked_value - open_cost),
        "marked_equity": _text(cash + marked_value),
        "marked_pnl_vs_bankroll": _text(cash + marked_value - bankroll),
        "positions_without_mark": unmarked,
        "eur_per_quote": _text(rate),
    }
    exposure = {
        "open_positions": len(open_positions),
        "closed_positions": len(closed),
        "unresolved_markets": len(by_market),
        "one_leg_markets": one_leg_markets,
        "naked_potential_loss": _text(sum((_dec(row["potential_loss"]) for row in open_positions if row["exposed"]), ZERO)),
        "capital_utilization_at_end": _text(reserved / bankroll) if bankroll else None,
        "mean_holding_seconds_closed": _text(Decimal(str(statistics.mean(holdings)))) if holdings else None,
    }

    caveats = []
    if len(fills_rows) < MIN_FILLS:
        caveats.append(f"sample: only {len(fills_rows)} fills (< {MIN_FILLS}); no performance conclusion is supported")
    if len(days) < MIN_DAYS:
        caveats.append(f"sample: events cover {len(days)} UTC day(s) (< {MIN_DAYS}); regime and time-of-day effects are untested")
    if len(markets_with_fills) < MIN_MARKETS:
        caveats.append(f"sample: {len(markets_with_fills)} market(s) traded (< {MIN_MARKETS}); a single market is anecdote")
    caveats.append("sharpe/annualized return not reported: sample frequency and length are insufficient")
    if unmarked:
        caveats.append(f"{unmarked} open position(s) carry no mark and are valued at cost")
    if one_leg_markets:
        caveats.append(f"one-leg exposure in {len(one_leg_markets)} market(s): not a completed arbitrage")
    if not days:
        caveats.append("empty run: no events fall inside the run window")

    assumptions = [
        "paper fills do not move the real book; the session instead remembers the quantity it took per (token, side, price) level and offers only the remaining depth until a new snapshot or a size-increasing delta replenishes the level",
        "with latency > 0 an approved intent executes against the book as of decision_at + latency (the book just before the first event received at or after that instant); intents still pending when the session ends never execute (gated as session_ended_before_execution)",
        "fees come from each market's stored schedule; unknown fees reject the entry",
        "open naked positions are marked at the stored best bid (liquidation value), hedged sets at cost; marks are refreshed when an intent is evaluated and at session end; payouts are realized only on a market_resolved event",
        f"EUR conversion: {metrics.get('eur_conversion', 'not recorded')}",
        f"config identity: {metrics.get('config_identity', 'not recorded')}",
    ]
    if metrics.get("mode") == "replay":
        assumptions.append(
            f"replay of {metrics.get('source_database')} from {metrics.get('range_start')} to {metrics.get('range_end')}"
        )
    return RunReport(
        run_id=run_id, status=run["status"], stop_reason=run["stop_reason"], started_at=run["started_at"],
        ended_at=run["ended_at"], sample=sample, opportunities=opportunities, decisions=decisions_summary,
        execution=execution, pnl=pnl, exposure=exposure, assumptions=assumptions, caveats=caveats,
    )


def build_sensitivity(
    config, source_path: Path, start: datetime, end: datetime, latencies_ms: list[int],
) -> list[SensitivityRow]:
    """Replay the same recording under each latency; rows keep the requested order, no best case is picked."""
    import asyncio

    from prediction_engine.replay import ReplayRunner, load_replay_items
    from prediction_engine.storage import MarketRepository

    rows: list[SensitivityRow] = []
    source = Database.open_readonly(source_path)
    try:
        markets = MarketRepository(source).load_all()
        with tempfile.TemporaryDirectory() as scratch:
            for latency in latencies_ms:
                variant = config.model_copy(update={"latency_ms": latency})
                path = Path(scratch) / f"latency-{latency}.db"
                runner = ReplayRunner(
                    variant, markets=markets, database_path=path, run_id=f"sensitivity-{latency}",
                    metrics={"source_database": source_path.name, "range_start": start.isoformat(), "range_end": end.isoformat()},
                )
                asyncio.run(runner.run(load_replay_items(source, start, end), 0.0, started_at=start))
                replayed = Database.open_readonly(path)
                try:
                    report = build_report(replayed, f"sensitivity-{latency}")
                finally:
                    replayed.connection.close()
                rows.append(SensitivityRow(
                    latency_ms=latency, fills=report.execution["fills"], fees=report.execution["fees"],
                    realized_pnl=report.pnl["realized_pnl"], marked_pnl=report.pnl["marked_pnl_vs_bankroll"],
                    rejected_by_reason=report.decisions["rejected_by_reason"],
                ))
    finally:
        source.connection.close()
    return rows
