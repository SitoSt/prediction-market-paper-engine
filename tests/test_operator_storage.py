import json
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW
from test_memecoin_models import trade

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.operator_storage import (
    OperatorStore,
    PositionRow,
    ReplayDivergence,
    to_json,
)
from prediction_engine.memecoin.plan import build_plan
from prediction_engine.memecoin.strategies_v2 import SignalRecord
from prediction_engine.storage import Database


@pytest.fixture
def store(tmp_path):
    database = Database.open(tmp_path / "m.db")
    yield OperatorStore(database)
    database.close()


def signal(**overrides):
    fields = {
        "signal_id": "breakout_24h|MintA|100", "strategy": "breakout_24h", "strategy_version": "1",
        "reason": "breakout_24h", "mint": "MintA", "pool_address": "pool-1", "pool_changed": False, "slot": 100,
        "decided_at": NOW, "price_usd": Decimal("1.02"), "price_sol": None, "max_24h_usd": Decimal(1),
        "return_12": None, "liquidity_usd": Decimal(100000), "liquidity_12_ago_usd": None, "h1_change_pct": None,
        "h24_change_pct": None, "observed_slots": 288, "max_gap_slots": 0, "anchored": True, "warm": True,
        "universe_size": 1,
    }
    fields.update(overrides)
    return SignalRecord(**fields)


def test_v9_adds_the_operator_tables(store):
    assert {"operator_runs", "operator_trades", "operator_signals", "operator_portfolios",
            "operator_positions"} <= store.database.table_names()


def test_a_run_keeps_its_first_snapshot_fingerprint_and_heartbeat(store):
    store.begin_run("op-1", NOW, 42, "abc", ("breakout_24h", "no_trade"))
    store.heartbeat("op-1", NOW + timedelta(seconds=60), last_event_at=NOW + timedelta(seconds=30))
    run = store.run("op-1")
    assert (run.first_snapshot_id, run.settings_fingerprint, run.strategies) == (42, "abc", ("breakout_24h", "no_trade"))
    assert run.heartbeat_at == NOW + timedelta(seconds=60) and run.last_event_at == NOW + timedelta(seconds=30)
    store.close_run("op-1", NOW, "stopped", "signal")
    assert store.run("op-1").status == "stopped"
    store.mark_running("op-1")
    assert store.run("op-1").status == "running" and store.run("missing") is None


def test_trades_keep_plan_and_rate_and_a_rewrite_must_be_identical(store):
    plan = build_plan(Decimal("0.1"), NOW, MemecoinSettings())
    buy = trade(trade_id="op-1-t1", reason="breakout_24h")
    store.record_trade("op-1", "breakout_24h", buy, Decimal(150), plan)
    store.record_trade("op-1", "breakout_24h", buy, Decimal(150), plan)          # a restart replays it: no-op
    assert store.trades("op-1") == [buy]
    stored = store.database.connection.execute("SELECT sol_usd, plan_json FROM operator_trades").fetchone()
    assert stored["sol_usd"] == "150" and json.loads(stored["plan_json"])["max_hold"] == 86400.0
    with pytest.raises(ReplayDivergence):
        store.record_trade("op-1", "breakout_24h", trade(trade_id="op-1-t1", usd_amount=Decimal(11)), Decimal(150), plan)


def test_signals_are_written_once_and_resolved_by_position(store):
    store.record_signal("op-1", signal(), "queued", "p1")
    store.record_signal("op-1", signal(), "queued", "p1")
    store.resolve_signal("op-1", "breakout_24h", "p1", "filled", "op-1-t1", NOW + timedelta(seconds=30))
    [row] = store.signals("op-1")
    assert (row["outcome"], row["buy_trade_id"], row["position_id"]) == ("filled", "op-1-t1", "p1")
    assert json.loads(row["record_json"])["price_usd"] == "1.02"
    with pytest.raises(ReplayDivergence):
        store.record_signal("op-1", signal(price_usd=Decimal("1.03")), "queued", "p1")


def test_the_portfolio_row_and_the_open_positions_are_replaced_together(store):
    position = PositionRow("p1", "solana", "pool-1", NOW, Decimal(5), Decimal("0.1"), False, False, "seen", None)
    with store.transaction():
        store.save_portfolio("op-1", "dip_reversion", capital_sol=Decimal("0.2"), cash_sol=Decimal("0.17"),
                             locked_sol=Decimal("0.00149"), equity_sol=Decimal("0.199"), halted=False, halted_at=None,
                             positions=[position], updated_at=NOW)
    store.save_portfolio("op-1", "dip_reversion", capital_sol=Decimal("0.2"), cash_sol=Decimal("0.2"),
                         locked_sol=Decimal(0), equity_sol=Decimal("0.2"), halted=False, halted_at=None, positions=[],
                         updated_at=NOW)
    [portfolio] = store.portfolios("op-1")
    assert portfolio["cash_sol"] == "0.2" and portfolio["open_positions"] == 0 and store.positions("op-1") == []


def test_a_failed_transaction_leaves_nothing_behind(store):
    with pytest.raises(RuntimeError), store.transaction():
        store.record_signal("op-1", signal(), "queued", "p1")
        raise RuntimeError("boom")
    assert store.signals("op-1") == []


def test_to_json_is_canonical():
    assert to_json({"b": Decimal("1.0"), "a": NOW}) == '{"a":"2026-10-09T12:00:00+00:00","b":"1.0"}'
