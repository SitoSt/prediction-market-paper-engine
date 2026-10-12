"""The dashboard reads the operator v2 tables (operator_*) and DexScreener snapshots, not only the old engine's."""

import json
from datetime import UTC, datetime
from decimal import Decimal

from memecoin_helpers import dex_item
from web_helpers import make_database

from prediction_engine.memecoin.models import MemeTrade
from prediction_engine.web.deltas import DeltaTracker
from prediction_engine.web.readers import open_readonly

NOW = datetime(2026, 10, 12, 12, tzinfo=UTC)
T0 = "2026-10-12T10:00:00+00:00"
T1 = "2026-10-12T10:05:00+00:00"
RUN = "op-1"
STRATEGY = "breakout_24h"
PORTFOLIO = f"{RUN}/{STRATEGY}"
POOL = "pair-1"


def tracker(path):
    return DeltaTracker(open_readonly(path), source="memecoin", clock=lambda: NOW)


def of(messages, kind):
    return [message for message in messages if message.kind == kind]


def make(tmp_path):
    database = make_database(tmp_path, "memecoin.db")
    database.connection.execute(
        "INSERT INTO operator_runs(run_id, started_at, first_snapshot_id, settings_fingerprint, strategies_json, status) "
        "VALUES (?, ?, 1, 'f', '[]', 'running')", (RUN, T0))
    insert_snapshot(database, "dexscreener", POOL, json.dumps(dex_item(POOL)))
    return database


def insert_snapshot(database, source, pool, raw, at=T0):
    database.connection.execute(
        "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) VALUES ('solana', ?, ?, ?, ?)",
        (pool, source, at, raw))


def save_portfolio(database, *, cash="0.15", locked="0.05", equity="0.21", at=T0):
    database.connection.execute(
        "INSERT OR REPLACE INTO operator_portfolios(run_id, strategy, capital_sol, cash_sol, locked_sol, equity_sol, halted, "
        "halted_at, open_positions, updated_at) VALUES (?, ?, '0.2', ?, ?, ?, 0, NULL, 1, ?)",
        (RUN, STRATEGY, cash, locked, equity, at))


def save_position(database, position_id="pos-1"):
    database.connection.execute(
        "INSERT INTO operator_positions(run_id, strategy, position_id, network, pool_address, opened_at, quantity, "
        "entry_price_usd, exit_pending, stuck, verify_state, verify_since) VALUES (?, ?, ?, 'solana', ?, ?, '1000', '0.5', 0, 0, 'seen', NULL)",
        (RUN, STRATEGY, position_id, POOL, T0))


def save_trade(database, trade_id="t1", side="buy", status="filled"):
    trade = MemeTrade(
        trade_id=trade_id, position_id="pos-1", network="solana", pool_address=POOL, side=side, status=status,
        quantity=Decimal(1000), usd_amount=Decimal(30), price_usd=Decimal("0.03"), fee_usd=Decimal("0.1"),
        decided_at=datetime.fromisoformat(T0), executed_at=datetime.fromisoformat(T1),
    )
    database.connection.execute(
        "INSERT INTO operator_trades(run_id, strategy, trade_id, position_id, side, status, reason, sol_usd, plan_json, trade_json) "
        "VALUES (?, ?, ?, 'pos-1', ?, ?, NULL, '150', NULL, ?)", (RUN, STRATEGY, trade_id, side, status, trade.model_dump_json()))


def save_signal(database, signal_id="s1", outcome="queued"):
    record = {"signal_id": signal_id, "strategy": STRATEGY, "reason": "breakout", "pool_address": POOL}
    database.connection.execute(
        "INSERT INTO operator_signals(run_id, signal_id, strategy, mint, pool_address, slot, decided_at, record_json, outcome) "
        "VALUES (?, ?, ?, 'MintA', ?, 5, ?, ?, ?)", (RUN, signal_id, STRATEGY, POOL, T0, json.dumps(record), outcome))


def test_dexscreener_snapshots_become_named_asset_ticks(tmp_path):
    make(tmp_path)
    ticks = of(tracker(tmp_path / "memecoin.db").snapshot(), "asset_tick")
    assert [(t.data["pool_address"], t.data["name"], t.data["price_usd"]) for t in ticks] == [(POOL, "AAA/SOL", "0.5")]


def test_feed_control_rows_are_not_assets_and_are_not_counted_as_skipped(tmp_path):
    database = make(tmp_path)
    delta = tracker(tmp_path / "memecoin.db")
    delta.snapshot()
    for source in ("dexscreener_request", "verification", "watch_state"):
        insert_snapshot(database, source, "batch", json.dumps({"state": "x"}))
    new = delta.poll()
    assert of(new, "asset_tick") == [] and delta.skipped == 0
    assert len(of(new, "pipeline_event")) == 3


def test_operator_portfolio_is_a_portfolio_per_strategy_with_its_strategy_as_label(tmp_path):
    database = make(tmp_path)
    save_portfolio(database)
    delta = tracker(tmp_path / "memecoin.db")
    first = delta.snapshot()
    portfolio = of(first, "portfolio")[0].data
    assert (portfolio["run_id"], portfolio["cash"], portfolio["reserved"]) == (PORTFOLIO, "0.15", "0.05")
    assert portfolio["unit"] == "SOL" and portfolio["equity"] == "0.21"
    health = [m.data for m in of(first, "health") if m.data.get("run_id") == PORTFOLIO]
    assert health and health[0]["strategy"] == STRATEGY and health[0]["scope"] == "run" and health[0]["status"] == "running"

    assert delta.poll() == []
    save_portfolio(database, cash="0.25", locked="0.0", at=T1)
    assert [m.data["cash"] for m in of(delta.poll(), "portfolio")] == ["0.25"]


def test_operator_positions_show_the_asset_name_and_a_closed_one_is_reported_as_closed(tmp_path):
    database = make(tmp_path)
    save_position(database)
    delta = tracker(tmp_path / "memecoin.db")
    position = of(delta.snapshot(), "position")[0].data
    assert (position["run_id"], position["market_id"], position["token_id"]) == (PORTFOLIO, "AAA/SOL", "pos-1")
    assert position["quantity"] == "1000" and position["entry_price_usd"] == "0.5"

    database.connection.execute("DELETE FROM operator_positions")
    closed = of(delta.poll(), "position")
    assert [(m.data["market_id"], m.data["quantity"], m.data["exposed"]) for m in closed] == [("AAA/SOL", "0", False)]
    assert delta.poll() == [], "a closed position is reported once"


def test_operator_trades_are_fills_with_the_asset_name(tmp_path):
    database = make(tmp_path)
    delta = tracker(tmp_path / "memecoin.db")
    delta.snapshot()
    save_trade(database)
    new = delta.poll()
    fill = of(new, "fill")[0].data
    assert (fill["run_id"], fill["trade_id"], fill["market_id"], fill["side"], fill["status"]) == (
        PORTFOLIO, "t1", "AAA/SOL", "buy", "filled")
    assert fill["price_usd"] == "0.03" and fill["fee_usd"] == "0.1"
    assert [m.data["stage"] for m in of(new, "pipeline_event")] == ["execution"]


def test_operator_signals_are_decisions_accepted_when_queued(tmp_path):
    database = make(tmp_path)
    delta = tracker(tmp_path / "memecoin.db")
    delta.snapshot()
    save_signal(database, "s1", "queued")
    save_signal(database, "s2", "cooldown")
    decisions = of(delta.poll(), "decision")
    assert [(m.data["intent_id"], m.data["allowed"], m.data["reason_code"], m.data["market_id"]) for m in decisions] == [
        ("s1", True, None, "AAA/SOL"), ("s2", False, "cooldown", "AAA/SOL")]


def test_an_unknown_pool_falls_back_to_its_address(tmp_path):
    database = make(tmp_path)
    database.connection.execute("DELETE FROM meme_snapshots")
    save_position(database)
    position = of(tracker(tmp_path / "memecoin.db").snapshot(), "position")[0].data
    assert position["market_id"] == POOL
