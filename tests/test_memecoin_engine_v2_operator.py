"""Engine v2 additions for the operator (plan C): decision codes, watched pools, unseen-position consequences."""

from decimal import Decimal

from test_memecoin_engine_v2 import make_engine, only, snap, tsnap

from prediction_engine.memecoin.strategy import Enter

KEY = ("solana", "pool-1")


class Once:
    """Asks to enter on every snapshot, whatever it holds: the engine must say what it did each time."""

    name = "once"
    version = "1"

    def on_snapshot(self, snapshot, positions):
        return [Enter(Decimal(0), "once")]


def test_every_enter_gets_a_decision_and_silent_drops_write_no_trade_row():
    engine = make_engine(Once(), reentry_cooldown_seconds=3600, plan_max_hold_seconds=60,
                         plan_max_hold_after_partial_seconds=60)
    engine.process(tsnap("pool-1", 0))                 # queued
    engine.process(tsnap("pool-1", 2))                 # the buy is still pending
    engine.process(tsnap("pool-1", 10))                # filled at 10 s, then a position is open
    engine.process(tsnap("pool-1", 80))                # max hold 60 s: a sell is queued
    engine.process(tsnap("pool-1", 90))                # sold; inside the cooldown
    outcomes = [(d.outcome, d.position_id) for d in engine.drain_decisions()]
    assert outcomes == [("queued", "p1"), ("buy_pending", None), ("position_open", None), ("position_open", None),
                        ("reentry_cooldown", None)]
    assert [t.side for t in engine.trades] == ["buy", "sell"]           # the drops left no row and moved no id
    assert engine.drain_decisions() == []


def test_a_rejected_entry_carries_its_code_and_position_id():
    engine = make_engine(Once(), max_size_liquidity_fraction=0.00001)
    engine.process(snap(at=0))
    [decision] = engine.drain_decisions()
    assert (decision.outcome, decision.position_id, decision.reason) == ("size_over_liquidity_cap", "p1", "once")


def test_watched_keys_are_live_positions_and_pending_buys():
    engine = make_engine(Once())
    engine.process(snap("a", 0))
    assert engine.watched_keys() == {("solana", "a")}                   # pending buy
    engine.process(snap("a", 10))
    assert engine.watched_keys() == {("solana", "a")}                   # position
    engine.mark_dead(("solana", "a"), snap("a", 20).received_timestamp)
    assert engine.watched_keys() == set()                               # a dead position needs no polling


def test_a_pending_sell_never_expires_and_fills_on_the_next_snapshot_of_its_pool():
    engine = make_engine(plan_stop_pct=10)
    engine.process(snap(at=0))
    engine.process(snap(at=10))                                         # bought at 1.00
    engine.process(snap(at=20, price="0.80"))                           # stop: sell pending
    for k in range(1, 50):
        engine.process(snap("other", at=20 + k * 600))                  # hours of other pools, none of this one
    assert engine.positions[0].exit_pending
    engine.process(snap(at=40000, price="0.80"))
    assert only(engine.trades, "sell", "filled").reason == "stop_loss"


def test_halt_liquidation_of_another_pool_waits_for_that_pool_and_fills_there():
    engine = make_engine(halt_drawdown=0.01, plan_stop_pct=90)
    for pool in ("a", "b"):
        engine.process(snap(pool, 0))
        engine.process(snap(pool, 10))
    engine.process(snap("a", 20, price="0.50"))                         # a's crash halts the engine
    assert engine.halted
    assert [t.pool_address for t in engine.trades if t.side == "sell"] == []
    engine.process(snap("a", 30, price="0.50"))
    engine.process(snap("b", 300))
    sells = [(t.pool_address, t.reason, t.executed_at) for t in engine.trades if t.side == "sell"]
    assert sells == [("a", "halt_liquidation", snap("a", 30).received_timestamp),
                     ("b", "halt_liquidation", snap("b", 300).received_timestamp)]


def test_mark_dead_is_a_total_loss_like_a_rug_and_cancels_the_pending_sell():
    engine = make_engine(plan_stop_pct=10, account_deposit_sol=0.001)
    engine.process(snap(at=0))
    engine.process(snap(at=10))
    engine.process(snap(at=20, price="0.80"))                           # sell pending
    cash = engine.cash_sol
    at = snap(at=4000).received_timestamp
    assert engine.mark_dead(KEY, at) == 1 and engine.mark_dead(KEY, at) == 0
    dead = only(engine.trades, "sell", "rejected")
    assert (dead.reason, dead.usd_amount, dead.executed_at) == ("dead_confirmed", 0, at)
    assert engine.cash_sol == cash and engine.locked_sol == Decimal("0.001")
    assert engine.positions[0].stuck and not engine.positions[0].exit_pending
    engine.process(snap(at=5000, price="0.80"))                         # a late snapshot changes nothing
    assert [t.reason for t in engine.trades if t.side == "sell"] == ["dead_confirmed"]


def test_close_unverified_uses_the_last_snapshot_minus_the_surcharge_never_above_its_liquidity():
    engine = make_engine(account_deposit_sol=0.001)
    engine.process(snap(at=0))
    engine.process(snap(at=10))
    position = engine.positions[0]
    cash = engine.cash_sol
    at = snap(at=90000).received_timestamp
    assert engine.close_unverified(KEY, at, Decimal("0.3")) == 1
    sale = only(engine.trades, "sell", "filled")
    assert sale.reason == "unverified_close" and sale.executed_at == at
    assert sale.usd_amount == position.quantity * Decimal("0.7")       # dex fee is 0 in these settings
    assert engine.cash_sol == cash + sale.usd_amount / 100 + Decimal("0.001")
    assert engine.positions == () and engine.locked_sol == 0


def test_close_unverified_is_capped_by_the_liquidity_of_the_last_snapshot():
    engine = make_engine(max_size_liquidity_fraction=1)
    engine.process(snap(at=0, liquidity="10"))
    engine.process(snap(at=10, liquidity="10"))
    engine.process(snap(at=20, liquidity="2"))                          # the last thing seen: a thin pool
    engine.close_unverified(KEY, snap(at=90000).received_timestamp, Decimal("0.3"))
    sale = only(engine.trades, "sell", "filled")
    assert sale.usd_amount < engine.trades[0].quantity * Decimal("0.7")  # the liquidity pays less than the surcharge


def test_a_rugged_position_stays_stuck_instead_of_being_closed_unverified():
    engine = make_engine(operator_rug_rate=1, halt_drawdown=0.99)
    engine.process(snap(at=0))
    engine.process(snap(at=10))
    engine.close_unverified(KEY, snap(at=90000).received_timestamp, Decimal("0.3"))
    assert only(engine.trades, "sell", "rejected").reason == "unsellable" and engine.positions[0].stuck
