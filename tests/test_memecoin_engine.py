from decimal import Decimal

import pytest
from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.engine import MemeEngine
from prediction_engine.memecoin.strategy import Enter, Exit


class Scripted:
    """Enters once per pool at its first snapshot; exits when the price reaches `target`."""

    name = "scripted"
    version = "1"

    def __init__(self, usd="10", target=None):
        self.usd = Decimal(usd)
        self.target = target and Decimal(target)

    def on_snapshot(self, snapshot, positions):
        if positions:
            held = [p for p in positions if not p.exit_pending]
            if self.target is not None and snapshot.price_usd >= self.target and held:
                return [Exit(held[0].position_id, "target")]
            return []
        return [Enter(self.usd, "scripted")]


def settings(**overrides):
    fields = {
        "dex_fee_rate": 0, "network_fee_usd": 0, "latency_seconds": 5, "rug_rate": 0,
        "bankroll_usd": 100, "order_usd": 10, "max_slippage": 0.5, "max_open_positions": 3,
    }
    fields.update(overrides)
    return MemecoinSettings(**fields)


def run(engine, snapshots):
    for snapshot in snapshots:
        engine.process(snapshot)
    engine.finish()
    return engine.trades


def only(trades, side, status=None):
    found = [t for t in trades if t.side == side and (status is None or t.status == status)]
    assert len(found) == 1, found
    return found[0]


def test_buy_executes_on_the_first_snapshot_at_or_after_the_latency():
    engine = MemeEngine(settings(), Scripted(), run_id="r")
    trades = run(engine, [
        make_snapshot(at=0, price="0.01"),
        make_snapshot(at=3, price="0.50"),    # before the due time: must be ignored
        make_snapshot(at=5, price="0.02"),    # due exactly at decision + 5 s: executes here
        make_snapshot(at=9, price="0.03"),
    ])
    buy = only(trades, "buy", "filled")
    assert buy.executed_at == make_snapshot(at=5).received_timestamp
    assert buy.decided_at == make_snapshot(at=0).received_timestamp
    assert Decimal("0.0199") < buy.price_usd < Decimal("0.0201")      # priced off the 0.02 snapshot, not 0.01


def test_zero_latency_executes_on_the_deciding_snapshot():
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="r")
    engine.process(make_snapshot(at=0, price="0.01"))
    assert [t.status for t in engine.trades] == ["filled"]
    assert engine.trades[0].executed_at == engine.trades[0].decided_at


def test_round_trip_profit_matches_the_hand_calculation_with_no_costs():
    # fee 0, huge pool: buy 10 USD at 0.01, sell at 0.02 -> pnl about +10
    engine = MemeEngine(settings(latency_seconds=0), Scripted(target="0.02"), run_id="r")
    liquidity = "1000000000000"
    trades = run(engine, [make_snapshot(at=0, price="0.01", liquidity=liquidity), make_snapshot(at=10, price="0.02", liquidity=liquidity)])
    pnl = sum(t.cash_effect for t in trades)
    assert Decimal("9.99") < pnl < Decimal("10.01")
    assert only(trades, "sell", "filled").reason is None
    assert engine.cash > Decimal("109.99")


def test_costs_reduce_the_result():
    free = MemeEngine(settings(latency_seconds=0), Scripted(target="0.02"), run_id="r")
    paid = MemeEngine(settings(latency_seconds=0, dex_fee_rate=0.01, network_fee_usd=0.1), Scripted(target="0.02"), run_id="r")
    liquidity = "1000000000000"
    snaps = [make_snapshot(at=0, price="0.01", liquidity=liquidity), make_snapshot(at=10, price="0.02", liquidity=liquidity)]
    run(free, snaps)
    run(paid, snaps)
    assert paid.cash < free.cash - Decimal("0.3")


def test_thin_pool_rejects_the_buy_and_keeps_the_cash():
    engine = MemeEngine(settings(max_slippage=0.05), Scripted(), run_id="r")
    trades = run(engine, [make_snapshot(at=0, liquidity="100"), make_snapshot(at=6, liquidity="100")])
    slipped = [t for t in trades if t.reason == "slippage"]
    assert len(slipped) == 1, "the first order is rejected for slippage (the strategy re-enters on the next snapshot)"
    assert slipped[0].side == "buy" and slipped[0].cash_effect == 0
    assert engine.cash == Decimal(100)


def test_insufficient_cash_and_position_cap_reject_at_decision_time():
    engine = MemeEngine(settings(bankroll_usd=15, order_usd=10, latency_seconds=0), Scripted(), run_id="r")
    run(engine, [make_snapshot(pool="a"), make_snapshot(pool="b")])
    assert [t.status for t in engine.trades if t.side == "buy"] == ["filled", "rejected"]
    assert [t.reason for t in engine.trades if t.status == "rejected"] == ["insufficient_cash"]

    capped = MemeEngine(settings(max_open_positions=1, latency_seconds=0), Scripted(), run_id="r")
    run(capped, [make_snapshot(pool="a"), make_snapshot(pool="b")])
    assert [t.reason for t in capped.trades if t.status == "rejected"] == ["max_open_positions"]


def test_pending_buys_reserve_cash_so_two_orders_cannot_overspend():
    engine = MemeEngine(settings(bankroll_usd=15, order_usd=10, latency_seconds=5), Scripted(), run_id="r")
    run(engine, [make_snapshot(pool="a", at=0), make_snapshot(pool="b", at=1), make_snapshot(pool="a", at=6), make_snapshot(pool="b", at=7)])
    assert sum(1 for t in engine.trades if t.status == "filled") == 1
    assert engine.cash >= 0


def test_unsellable_position_stays_held_is_not_retried_and_is_marked_zero():
    engine = MemeEngine(settings(latency_seconds=0, rug_rate=1), Scripted(target="0.02"), run_id="r")
    trades = run(engine, [
        make_snapshot(at=0, price="0.01"),
        make_snapshot(at=10, price="0.02"),
        make_snapshot(at=20, price="0.03"),
        make_snapshot(at=30, price="0.04"),
    ])
    assert [t.reason for t in trades if t.status == "rejected"] == ["unsellable"]       # exactly one attempt
    mark = only(trades, "mark", "marked")
    assert mark.reason == "unsellable_at_end" and mark.usd_amount == 0 and mark.network_fee_usd == 0
    assert engine.cash == Decimal(90)


def test_open_position_is_marked_at_its_last_snapshot_even_if_the_pool_vanished():
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="r")
    liquidity = "1000000000000"
    run(engine, [
        make_snapshot(pool="a", at=0, price="0.01", liquidity=liquidity),
        make_snapshot(pool="a", at=10, price="0.05", liquidity=liquidity),   # last time pool a is seen
        make_snapshot(pool="b", at=50, price="0.01", liquidity=liquidity),
    ])
    marks = {t.pool_address: t for t in engine.trades if t.side == "mark"}
    assert set(marks) == {"a", "b"}
    assert marks["a"].reason == "open_at_end"
    assert marks["a"].executed_at == make_snapshot(at=10).received_timestamp
    assert Decimal("49.9") < marks["a"].usd_amount < Decimal("50.1")        # 1000 tokens * 0.05


def test_orders_pending_at_the_end_are_rejected_not_executed():
    engine = MemeEngine(settings(latency_seconds=60), Scripted(), run_id="r")
    trades = run(engine, [make_snapshot(at=0), make_snapshot(at=10)])
    assert [(t.side, t.status, t.reason) for t in trades] == [("buy", "rejected", "session_ended_before_execution")]
    assert engine.cash == Decimal(100)


def test_pending_sell_at_the_end_keeps_the_position_marked():
    engine = MemeEngine(settings(latency_seconds=100), Scripted(target="0.02"), run_id="r")
    liquidity = "1000000000000"
    trades = run(engine, [
        make_snapshot(at=0, price="0.01", liquidity=liquidity), make_snapshot(at=100, price="0.01", liquidity=liquidity),
        make_snapshot(at=110, price="0.02", liquidity=liquidity),
    ])
    assert [t.reason for t in trades if t.status == "rejected"] == ["session_ended_before_execution"]
    assert only(trades, "mark", "marked").reason == "open_at_end"


def test_identical_snapshot_timestamps_are_processed_in_the_given_order():
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="r")
    run(engine, [make_snapshot(pool="a", at=0), make_snapshot(pool="b", at=0), make_snapshot(pool="c", at=0)])
    assert [t.pool_address for t in engine.trades if t.side == "buy"] == ["a", "b", "c"]


def test_runs_are_deterministic():
    snaps = [make_snapshot(pool=f"p{i % 3}", at=i * 7, price=str(0.01 + i * 0.001)) for i in range(30)]

    def go():
        engine = MemeEngine(settings(rug_rate=0.3, seed=2), Scripted(target="0.02"), run_id="r")
        return run(engine, snaps)

    assert go() == go()


def test_trades_are_persisted_when_a_repository_is_given(tmp_path):
    from prediction_engine.memecoin.storage import TradeRepository
    from prediction_engine.storage import Database

    database = Database.open(tmp_path / "m.db")
    repo = TradeRepository(database)
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="r", trades=repo)
    run(engine, [make_snapshot(at=0)])
    assert repo.list("r") == engine.trades and len(engine.trades) == 2   # filled buy + end mark
    database.close()


def test_trade_ids_are_unique_and_stable():
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="run-x")
    run(engine, [make_snapshot(pool="a"), make_snapshot(pool="b")])
    ids = [t.trade_id for t in engine.trades]
    assert len(set(ids)) == len(ids) and all(i.startswith("run-x-t") for i in ids)


@pytest.mark.parametrize("latency", [0, 5])
def test_no_crash_on_zero_liquidity_snapshots(latency):
    engine = MemeEngine(settings(latency_seconds=latency), Scripted(target="0.02"), run_id="r")
    run(engine, [make_snapshot(at=0, liquidity="0"), make_snapshot(at=6, liquidity="0")])
    assert all(t.status != "filled" for t in engine.trades if t.side == "buy")


def test_a_pool_is_entered_at_most_once_per_run():
    # After a completed round trip the strategy wants back in on the same pump; repeated entries on one
    # pool would be quoted against independent snapshots and inflate the result.
    engine = MemeEngine(settings(latency_seconds=0), Scripted(target="0.02"), run_id="r")
    liquidity = "1000000000000"
    run(engine, [
        make_snapshot(at=0, price="0.01", liquidity=liquidity),
        make_snapshot(at=10, price="0.02", liquidity=liquidity),      # exit
        make_snapshot(at=20, price="0.01", liquidity=liquidity),      # the strategy would enter again here
        make_snapshot(at=30, price="0.01", liquidity=liquidity),
    ])
    assert [t.side for t in engine.trades if t.status == "filled"] == ["buy", "sell"]
    assert not [t for t in engine.trades if t.side == "mark"]


def test_a_rejected_entry_may_be_retried_on_a_later_snapshot():
    engine = MemeEngine(settings(latency_seconds=0, max_slippage=0.05), Scripted(), run_id="r")
    run(engine, [make_snapshot(at=0, liquidity="100"), make_snapshot(at=10, liquidity="100")])
    assert [t.reason for t in engine.trades if t.status == "rejected"] == ["slippage", "slippage"]


def staggered_losing_pools(count):
    """Pools entered one after another, each held past max_hold at a lower price (a small loss unless unsellable)."""
    snaps = []
    for i in range(count):
        base = i * 3000
        created_ago = 600 - base           # every pool is 600 s old at its first snapshot
        snaps += [
            make_snapshot(pool=f"s{i}", at=base, price="0.01", created_ago=created_ago),
            make_snapshot(pool=f"s{i}", at=base + 10, price="0.01", created_ago=created_ago),
            make_snapshot(pool=f"s{i}", at=base + 1900, price="0.0088", created_ago=created_ago),
            make_snapshot(pool=f"s{i}", at=base + 1950, price="0.0088", created_ago=created_ago),
        ]
    return snaps


def test_stuck_positions_do_not_occupy_position_slots_so_a_higher_rug_rate_never_costs_less():
    from prediction_engine.memecoin.strategies import NewPoolMomentum

    results = {}
    for rate in (0, 0.3, 1.0):
        cfg = settings(rug_rate=rate, bankroll_usd=1000, max_open_positions=3, latency_seconds=5)
        engine = MemeEngine(cfg, NewPoolMomentum(cfg), run_id="r")
        run(engine, staggered_losing_pools(12))
        opened = sum(1 for t in engine.trades if t.side == "buy" and t.status == "filled")
        results[rate] = (opened, sum(t.cash_effect for t in engine.trades))
    assert results[0][0] == results[0.3][0] == results[1.0][0] == 12, "a stuck position must not freeze the strategy"
    assert results[0][1] >= results[0.3][1] >= results[1.0][1]
    assert results[1.0][1] < results[0][1]


def test_a_pending_buy_whose_pool_is_never_seen_again_expires_and_frees_its_slot_and_cash():
    engine = MemeEngine(settings(max_open_positions=1, latency_seconds=5, bankroll_usd=15), Scripted(), run_id="r")
    engine.process(make_snapshot(pool="ghost", at=0))          # decided, never executable again
    engine.process(make_snapshot(pool="real", at=2000))        # far past due + grace: the ghost order expires
    engine.process(make_snapshot(pool="real", at=2010))
    reasons = [(t.pool_address, t.status, t.reason) for t in engine.trades]
    assert ("ghost", "rejected", "no_snapshot_after_latency") in reasons
    assert any(t.pool_address == "real" and t.side == "buy" and t.status == "filled" for t in engine.trades), reasons
    assert engine.cash == Decimal(5)


def test_a_pending_sell_that_expires_leaves_the_position_exitable_and_marked():
    engine = MemeEngine(settings(latency_seconds=5), Scripted(target="0.02"), run_id="r")
    liquidity = "1000000000000"
    engine.process(make_snapshot(pool="a", at=0, price="0.01", liquidity=liquidity))
    engine.process(make_snapshot(pool="a", at=10, price="0.01", liquidity=liquidity))     # bought
    engine.process(make_snapshot(pool="a", at=20, price="0.02", liquidity=liquidity))     # sell decided, due 25
    engine.process(make_snapshot(pool="b", at=5000, price="0.01", liquidity=liquidity))   # pool a never seen again
    engine.finish()
    assert [t.reason for t in engine.trades if t.side == "sell"] == ["no_snapshot_after_latency"]
    assert [t.reason for t in engine.trades if t.side == "mark" and t.pool_address == "a"] == ["open_at_end"]
