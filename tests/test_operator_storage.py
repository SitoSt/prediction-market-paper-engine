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


def test_a_closed_run_keeps_its_last_row_and_a_resume_reopens_it(store):
    store.begin_run("op-1", NOW, 5, "abc", ("no_trade",))
    assert store.run("op-1").last_snapshot_id is None
    store.close_run("op-1", NOW, "stopped", "signal", last_snapshot_id=17)
    assert store.run("op-1").last_snapshot_id == 17 and store.run_bound("op-1") == 17
    store.mark_running("op-1")
    assert store.run("op-1").last_snapshot_id is None and store.run_bound("op-1") is None


def test_an_unclosed_run_ends_right_before_the_next_run_started(store):
    store.begin_run("a", NOW, 5, "abc", ("no_trade",))
    store.begin_run("b", NOW + timedelta(hours=1), 40, "abc", ("no_trade",))
    store.begin_run("c", NOW + timedelta(hours=2), 90, "abc", ("no_trade",))
    assert (store.run_bound("a"), store.run_bound("b"), store.run_bound("c")) == (39, 89, None)


def test_a_v9_database_created_before_the_last_row_column_gains_it(tmp_path):
    path = tmp_path / "old.db"
    database = Database.open(path)
    database.connection.execute("ALTER TABLE operator_runs DROP COLUMN last_snapshot_id")
    database.close()
    reopened = Database.open(path)
    columns = {row["name"] for row in reopened.connection.execute("PRAGMA table_info(operator_runs)")}
    assert "last_snapshot_id" in columns and reopened.schema_version == 9
    reopened.close()


def test_a_rewritten_signal_must_keep_its_decision_and_position(store):
    store.record_signal("op-1", signal(), "position_open", None)
    with pytest.raises(ReplayDivergence):
        store.record_signal("op-1", signal(), "queued", "p1")
    store.record_signal("op-1", signal(signal_id="s2"), "queued", "p2")
    with pytest.raises(ReplayDivergence):
        store.record_signal("op-1", signal(signal_id="s2"), "queued", "p3")
    store.resolve_signal("op-1", "breakout_24h", "p2", "filled", "t2", NOW)
    store.record_signal("op-1", signal(signal_id="s2"), "queued", "p2")       # a replay before its resolution
    with pytest.raises(ReplayDivergence):
        store.record_signal("op-1", signal(signal_id="s2"), "buy_pending", "p2")


def test_a_resolved_signal_is_never_resolved_differently(store):
    store.record_signal("op-1", signal(), "queued", "p1")
    store.resolve_signal("op-1", "breakout_24h", "p1", "filled", "t1", NOW)
    store.resolve_signal("op-1", "breakout_24h", "p1", "filled", "t1", NOW)                   # the same: fine
    for outcome, trade_id, when in (("no_snapshot_after_latency", "t1", NOW), ("filled", "t9", NOW),
                                    ("filled", "t1", NOW + timedelta(seconds=1))):
        with pytest.raises(ReplayDivergence):
            store.resolve_signal("op-1", "breakout_24h", "p1", outcome, trade_id, when)
    [row] = store.signals("op-1")
    assert (row["outcome"], row["buy_trade_id"], row["executed_at"]) == ("filled", "t1", NOW.isoformat())
