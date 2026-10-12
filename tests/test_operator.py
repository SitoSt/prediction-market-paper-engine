"""Operator core (plan C): portfolios per strategy, signals with decisions, unseen-position money, invariants."""

from decimal import Decimal

import pytest
from memecoin_helpers import make_snapshot
from operator_helpers import REF, Cheap, at, make_strategies, op_settings, tracker

from prediction_engine.memecoin.feed import CallbackFatal
from prediction_engine.memecoin.operator import Operator, OperatorFault
from prediction_engine.memecoin.operator_storage import OperatorStore
from prediction_engine.memecoin.verification import VerifyState
from prediction_engine.memecoin.watch import WSOL
from prediction_engine.storage import Database

KEY = ("solana", "pool-1")


def everyone(_at):
    return frozenset({"MintA", "MintB"})


@pytest.fixture
def store(tmp_path):
    database = Database.open(tmp_path / "m.db")
    store = OperatorStore(database)
    store.begin_run("op", at(0), 1, "fp", ("cheap", "no_trade"))
    yield store
    database.close()


def make(store, rates=None, settings=None, strategies=None):
    rates = rates or tracker(*range(0, 40000, 600))
    factory = strategies or make_strategies
    return Operator(settings or op_settings(), store, run_id="op", sol_usd=rates, universe=everyone,
                    strategies=factory(everyone, rates))


def snap(seconds, price="1.00", pool="pool-1", mint="MintA", liquidity="250000"):
    return make_snapshot(pool=pool, at=seconds, price=price, liquidity=liquidity, token=mint)


def outcomes(store):
    return [(row["outcome"], row["position_id"]) for row in store.signals("op")]


def test_a_signal_is_stored_queued_then_resolved_by_its_fill(store):
    operator = make(store)
    operator.on_snapshot(snap(0, "1.00"))
    operator.on_snapshot(snap(300, "0.94"))                     # crossing: Enter, queued
    assert outcomes(store) == [("queued", "p1")]
    assert operator.open_positions() == {KEY}                   # the pending buy is tier 0
    operator.on_snapshot(snap(330, "0.94"))                     # tier-0 poll: filled
    [row] = store.signals("op")
    assert (row["outcome"], row["buy_trade_id"]) == ("filled", "op-cheap-t1")
    trade = store.database.connection.execute("SELECT sol_usd, plan_json FROM operator_trades").fetchone()
    assert trade["sol_usd"] == "150" and trade["plan_json"] is not None


def test_a_signal_on_a_held_pool_is_stored_with_the_silent_drop_code(store):
    operator = make(store)
    for seconds, price in ((0, "1.00"), (300, "0.94"), (330, "0.94"), (600, "0.97"), (900, "0.94")):
        operator.on_snapshot(snap(seconds, price))
    assert outcomes(store) == [("filled", "p1"), ("position_open", None)]


def test_portfolios_and_positions_are_written_after_every_event(store):
    operator = make(store)
    for seconds, price in ((0, "1.00"), (300, "0.94"), (330, "0.94")):
        operator.on_snapshot(snap(seconds, price))
    portfolios = {row["strategy"]: row for row in store.portfolios("op")}
    assert portfolios["no_trade"]["cash_sol"] == "0.2" and portfolios["cheap"]["open_positions"] == 1
    [position] = store.positions("op")
    assert (position["strategy"], position["verify_state"], position["stuck"]) == ("cheap", "seen", 0)
    assert store.run("op").last_event_at == at(330)


def test_missing_and_verifying_cost_nothing_and_dead_confirmed_is_a_total_loss(store):
    operator = make(store)
    for seconds, price in ((0, "1.00"), (300, "0.94"), (330, "0.94")):
        operator.on_snapshot(snap(seconds, price))
    cash = operator.engines["cheap"].cash_sol
    operator.on_verification(KEY, VerifyState.MISSING, at(400))
    operator.on_verification(KEY, VerifyState.VERIFYING, at(460))
    assert operator.engines["cheap"].cash_sol == cash and store.positions("op")[0]["verify_state"] == "verifying"
    operator.on_verification(KEY, VerifyState.DEAD_CONFIRMED, at(2000))
    dead = [t for t in store.trades("op", "cheap") if t.reason == "dead_confirmed"]
    assert len(dead) == 1 and dead[0].usd_amount == 0
    assert store.positions("op")[0]["stuck"] == 1 and operator.open_positions() == set()


def test_an_indeterminate_position_is_closed_unverified_after_the_deadline(store):
    operator = make(store)
    for seconds, price in ((0, "1.00"), (300, "0.94"), (330, "0.94")):
        operator.on_snapshot(snap(seconds, price))
    operator.on_verification(KEY, VerifyState.VERIFYING, at(500))
    operator.on_verification(KEY, VerifyState.INDETERMINATE, at(1100))
    operator.on_snapshot(snap(4000, "1.00", pool="pool-2", mint="MintB"))     # 3500 s after: not yet
    operator.on_batch_end(at(4000))
    assert not any(t.reason == "unverified_close" for t in store.trades("op"))
    operator.on_snapshot(snap(4100, "1.00", pool="pool-2", mint="MintB"))     # 3600 s after the start: close
    assert not any(t.reason == "unverified_close" for t in store.trades("op"))  # ... once its batch is complete
    operator.on_batch_end(at(4100))
    [sale] = [t for t in store.trades("op", "cheap") if t.reason == "unverified_close"]
    assert sale.executed_at == at(4100) and sale.usd_amount > 0
    assert KEY not in operator.open_positions()


def test_nothing_is_closed_while_the_sol_reference_is_stale(store):
    operator = make(store, rates=tracker(0, 300))                              # the feed dies after 300 s
    for seconds, price in ((0, "1.00"), (300, "0.94"), (330, "0.94")):
        operator.on_snapshot(snap(seconds, price))
    operator.on_verification(KEY, VerifyState.INDETERMINATE, at(500))
    operator.on_verification(("solana", "other"), VerifyState.MISSING, at(90000))
    assert not any(t.side == "sell" for t in store.trades("op")) and operator.open_positions() == {KEY}


def test_an_unhealthy_last_snapshot_is_written_off_instead_of_sold(store):
    operator = make(store, settings=op_settings(max_size_liquidity_fraction=1))
    for seconds, price, liquidity in ((0, "1.00", "250000"), (300, "0.94", "250000"), (330, "0.94", "250000"),
                                      (360, "0.94", "50")):
        operator.on_snapshot(snap(seconds, price, liquidity=liquidity))
    operator.on_verification(KEY, VerifyState.VERIFYING, at(400))
    operator.on_verification(("solana", "other"), VerifyState.MISSING, at(4000))
    assert [t.reason for t in store.trades("op", "cheap") if t.side == "sell"] == ["unverified_unhealthy"]


def test_a_moving_no_trade_portfolio_stops_the_operator(store):
    def rogue(universe, rates):
        strategy = Cheap(universe=universe, sol_usd=rates)
        strategy.name = "no_trade"
        return {"no_trade": strategy}

    operator = make(store, strategies=rogue)
    operator.on_snapshot(snap(0, "1.00"))
    operator.on_snapshot(snap(300, "0.94"))
    with pytest.raises(OperatorFault, match="no_trade"):
        operator.on_snapshot(snap(330, "0.94"))
    assert store.trades("op") == []                                           # the failing event rolled back


def test_feed_callbacks_turn_operator_errors_into_a_fatal_stop(store):
    operator = make(store)
    on_snapshot, on_verification, _ = operator.feed_callbacks()
    operator.on_snapshot = lambda *_a, **_k: (_ for _ in ()).throw(KeyError("bug"))
    with pytest.raises(CallbackFatal, match="KeyError"):
        on_snapshot(snap(0))
    on_verification(KEY, VerifyState.MISSING, at(10))                         # MISSING is tolerated
    assert Operator(op_settings(), store, run_id="op", sol_usd=tracker(0), universe=everyone).engines.keys() == {
        "breakout_24h", "dip_reversion", "random_eligible_v2", "no_trade"}


def test_the_default_strategies_refuse_to_run_without_the_null_seed(store):
    with pytest.raises(ValueError, match="v2_null_seed"):
        Operator(op_settings(v2_null_seed=None), store, run_id="op", sol_usd=tracker(0), universe=everyone)


def test_every_portfolio_starts_with_its_own_capital(store):
    operator = make(store)
    assert {name: engine.cash_sol for name, engine in operator.engines.items()} == {
        "cheap": Decimal("0.2"), "no_trade": Decimal("0.2")}


def held_then_indeterminate(store, rates):
    operator = make(store, rates=rates)
    for seconds, price in ((0, "1.00"), (300, "0.94"), (330, "0.94")):
        operator.on_snapshot(snap(seconds, price))
    operator.on_verification(KEY, VerifyState.INDETERMINATE, at(500))
    return operator


def test_a_pool_seen_later_in_the_batch_that_ends_an_outage_is_not_closed(store):
    rates = tracker(0, 300)                                                    # the whole feed dies after 300 s
    rates.update(make_snapshot(pool=REF, at=9000, price="200", token=WSOL))    # back: the batch's reference first
    operator = held_then_indeterminate(store, rates)
    operator.on_snapshot(snap(9000, "1.00", pool="pool-2", mint="MintB"))     # batch [Y, X]
    operator.on_snapshot(snap(9000, "0.99"))
    assert not any(t.reason == "unverified_close" for t in store.trades("op"))
    operator.on_batch_end(at(9000))
    assert not any(t.reason == "unverified_close" for t in store.trades("op")) and KEY in operator.open_positions()


def test_the_unverified_close_converts_with_the_fresh_sol_rate(store):
    rates = tracker(0, 300)
    rates.update(make_snapshot(pool=REF, at=9000, price="200", token=WSOL))
    operator = held_then_indeterminate(store, rates)
    operator.on_verification(("solana", "other"), VerifyState.MISSING, at(9000))
    [row] = store.database.connection.execute(
        "SELECT sol_usd FROM operator_trades WHERE reason = 'unverified_close'").fetchall()
    assert row["sol_usd"] == "200"


def test_a_due_position_that_could_not_be_closed_stays_due(store, monkeypatch):
    operator = held_then_indeterminate(store, tracker(*range(0, 40000, 600)))
    engine = operator.engines["cheap"]
    real = engine.close_unverified
    monkeypatch.setattr(engine, "close_unverified", lambda *args: 0)          # e.g. no usable snapshot or rate yet
    operator.on_verification(("solana", "other"), VerifyState.MISSING, at(4200))
    assert KEY in operator.open_positions()
    monkeypatch.setattr(engine, "close_unverified", real)
    operator.on_verification(("solana", "other"), VerifyState.SEEN, at(4300))
    assert [t.reason for t in store.trades("op", "cheap") if t.side == "sell"] == ["unverified_close"]
