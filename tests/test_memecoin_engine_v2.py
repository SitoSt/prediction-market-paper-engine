from decimal import Decimal

import pytest
from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.engine_v2 import MemeEngineV2
from prediction_engine.memecoin.strategy import Enter, Exit

RATE = Decimal(100)


class Always:
    """Asks to enter whenever it holds nothing in the pool; the engine decides everything else."""

    name = "always"
    version = "1"

    def on_snapshot(self, snapshot, positions):
        return [] if positions else [Enter(Decimal(0), "always")]


def settings(**overrides):
    fields = {
        "dex_fee_rate": 0, "latency_seconds": 5, "operator_rug_rate": 0, "max_slippage": 0.5,
        "network_fee_sol": 0, "account_deposit_sol": 0,
    }
    fields.update(overrides)
    return MemecoinSettings(**fields)


def make_engine(strategy=None, sol_usd=None, **overrides):
    return MemeEngineV2(
        settings(**overrides), strategy or Always(), run_id="r", sol_usd=sol_usd or (lambda _s: RATE),
    )


def snap(pool="pool-1", at=0, price="1.00", liquidity="100000"):
    return make_snapshot(pool=pool, at=at, price=price, liquidity=liquidity)


def tsnap(pool, at, price="1.00"):
    return make_snapshot(pool=pool, at=at, price=price, liquidity="100000", token="tok")


def run(engine, snapshots):
    for snapshot in snapshots:
        engine.process(snapshot)
    engine.finish()
    return engine.trades


def only(trades, side, status=None):
    found = [t for t in trades if t.side == side and (status is None or t.status == status)]
    assert len(found) == 1, found
    return found[0]


def reasons(trades, side="buy", status="rejected"):
    return [t.reason for t in trades if t.side == side and t.status == status]


def test_buy_fills_on_the_next_snapshot_and_charges_sol():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=3, price="9"), snap(at=5)])
    buy = only(trades, "buy", "filled")
    assert buy.executed_at == snap(at=5).received_timestamp
    assert buy.usd_amount == Decimal("2.5")
    assert engine.cash_sol == Decimal("0.175")
    assert engine.sol_usd_by_trade[buy.trade_id] == RATE


def test_the_plan_is_fixed_at_the_fill_price():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5)])
    buy = only(trades, "buy", "filled")
    plan = engine.plans[buy.position_id]
    assert plan.entry_price_usd == buy.price_usd
    assert plan.stop_price_usd == pytest.approx(buy.price_usd * Decimal("0.9"))


def test_network_fee_and_account_deposit_leave_cash_but_the_deposit_is_locked():
    engine = make_engine(network_fee_sol=0.0002, account_deposit_sol=0.00149)
    run(engine, [snap(at=0), snap(at=5)])
    assert engine.cash_sol == Decimal("0.2") - Decimal("0.025") - Decimal("0.0002") - Decimal("0.00149")
    assert engine.locked_sol == Decimal("0.00149")


def test_size_over_one_percent_of_liquidity_is_rejected():
    engine = make_engine()
    trades = run(engine, [snap(at=0, liquidity="100"), snap(at=5, liquidity="100")])
    assert set(reasons(trades)) == {"size_over_liquidity_cap"}   # `Always` retries on every snapshot
    assert engine.cash_sol == Decimal("0.2")


def test_cash_reserve_limits_open_entries_to_four_with_default_capital():
    engine = make_engine()
    pools = [f"pool-{i}" for i in range(5)]
    trades = run(engine, [snap(p, 0) for p in pools] + [snap(p, 5) for p in pools])
    assert len([t for t in trades if t.side == "buy" and t.status == "filled"]) == 4
    assert set(reasons(trades)) == {"insufficient_cash"}


def test_open_risk_budget_counts_price_risk_per_entry():
    engine = make_engine(max_open_risk_fraction=0.1)
    trades = run(engine, [snap("a", 0), snap("b", 0), snap("a", 5), snap("b", 5)])
    assert len([t for t in trades if t.side == "buy" and t.status == "filled"]) == 1
    assert set(reasons(trades)) == {"risk_budget"}


def test_price_deviation_between_decision_and_fill_rejects_the_entry():
    engine = make_engine()
    trades = run(engine, [snap(at=0, price="1.00"), snap(at=5, price="1.10")])
    assert reasons(trades) == ["price_deviation", "session_ended_before_execution"]   # `Always` re-decides at 1.10
    assert engine.cash_sol == Decimal("0.2")


def test_a_non_positive_sol_rate_never_crashes_or_buys():
    engine = make_engine(sol_usd=lambda _s: Decimal(0))
    trades = run(engine, [snap(at=0), snap(at=5)])
    assert set(reasons(trades)) == {"no_sol_price"}
    assert engine.cash_sol == Decimal("0.2")


def test_engine_uses_the_operator_rug_rate_not_the_v1_one():
    engine = MemeEngineV2(MemecoinSettings(), Always(), run_id="r", sol_usd=lambda _s: RATE)
    assert engine._sim.rug_rate == Decimal("0.02")
    assert MemecoinSettings().rug_rate == 0.10


def test_the_strategy_cannot_choose_the_size_or_exit():
    class Loud:
        name = "loud"
        version = "1"

        def on_snapshot(self, snapshot, positions):
            if positions:
                return [Exit(positions[0].position_id, "strategy_exit")]
            return [Enter(Decimal(999), "loud")]

    engine = make_engine(Loud())
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10)])
    assert only(trades, "buy", "filled").usd_amount == Decimal("2.5")
    assert [t for t in trades if t.side == "sell"] == []


def test_pending_buys_without_a_later_snapshot_expire_and_release_cash():
    engine = make_engine()
    trades = run(engine, [snap("a", 0), snap("b", 5000)])
    assert reasons(trades) == ["no_snapshot_after_latency", "session_ended_before_execution"]
    assert engine.cash_sol == Decimal("0.2")


def sells(trades):
    return [t for t in trades if t.side == "sell" and t.status == "filled"]


def test_stop_loss_gap_down_fills_at_the_observed_worse_price():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.85"), snap(at=20, price="0.60")])
    sell = only(trades, "sell", "filled")
    assert sell.reason == "stop_loss"
    assert sell.price_usd == pytest.approx(Decimal("0.60"), rel=Decimal("0.001"))


def test_protective_sell_never_fills_better_than_its_level():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.89"), snap(at=20, price="0.97")])
    sell = only(trades, "sell", "filled")
    plan = engine.plans[sell.position_id]
    assert sell.usd_amount == pytest.approx(sell.quantity * plan.stop_price_usd)
    assert sell.usd_amount < sell.quantity * Decimal("0.97")


def test_protective_ceiling_counts_the_dex_fee():
    engine = make_engine(dex_fee_rate=0.005)
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.89"), snap(at=20, price="0.97")])
    sell = only(trades, "sell", "filled")
    stop = engine.plans[sell.position_id].stop_price_usd
    assert sell.usd_amount == pytest.approx(sell.quantity * stop * Decimal("0.995"))


def test_partial_then_trailing_stop_close_the_position_in_two_steps():
    engine = make_engine()
    trades = run(engine, [
        snap(at=0), snap(at=5), snap(at=10, price="1.16"), snap(at=20, price="1.20"),
        snap(at=30, price="1.30"), snap(at=40, price="1.15"), snap(at=50, price="1.14"),
    ])
    first, second = sells(trades)
    assert [first.reason, second.reason] == ["partial", "trailing_stop"]
    assert second.quantity == pytest.approx(first.quantity)
    assert [t for t in trades if t.side == "mark"] == []
    assert engine.cash_sol > Decimal("0.2")


def test_break_even_stop_after_the_partial():
    engine = make_engine()
    trades = run(engine, [
        snap(at=0), snap(at=5), snap(at=10, price="1.16"), snap(at=20, price="1.17"),
        snap(at=30, price="0.99"), snap(at=40, price="0.98"),
    ])
    assert [t.reason for t in sells(trades)] == ["partial", "break_even_stop"]


def test_cap_sells_everything_without_a_floor():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="1.60"), snap(at=20, price="1.55")])
    sell = only(trades, "sell", "filled")
    assert sell.reason == "cap"
    assert sell.price_usd == pytest.approx(Decimal("1.55"), rel=Decimal("0.001"))


def test_max_hold_exits_after_24_hours():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=86405), snap(at=86410)])
    assert only(trades, "sell", "filled").reason == "max_hold"


def test_reentry_in_the_same_pool_waits_for_the_cooldown():
    engine = make_engine()
    trades = run(engine, [
        snap(at=0), snap(at=5), snap(at=10, price="0.85"), snap(at=20, price="0.84"),
        snap(at=30, price="0.84"), snap(at=86430), snap(at=86440),
    ])
    buys = [t for t in trades if t.side == "buy"]
    assert [t.status for t in buys] == ["filled", "filled"]
    assert buys[1].executed_at == snap(at=86440).received_timestamp


def test_reentry_through_another_pool_of_the_same_token_waits_for_the_cooldown():
    engine = make_engine()
    trades = run(engine, [
        tsnap("pool-1", 0), tsnap("pool-1", 5), tsnap("pool-1", 10, "0.85"), tsnap("pool-1", 20, "0.84"),
        tsnap("pool-2", 30), tsnap("pool-2", 40), tsnap("pool-2", 86430), tsnap("pool-2", 86440),
    ])
    buys = [t for t in trades if t.side == "buy"]
    assert [(t.pool_address, t.status) for t in buys] == [("pool-1", "filled"), ("pool-2", "filled")]
    assert buys[1].executed_at == tsnap("pool-2", 86440).received_timestamp


def test_cash_effects_in_sol_reconcile_after_a_full_close_with_fees_and_deposit():
    engine = make_engine(dex_fee_rate=0.005, network_fee_sol=0.0002, account_deposit_sol=0.00149)
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.85"), snap(at=20, price="0.84")])
    assert engine.locked_sol == 0
    effect = sum(t.cash_effect for t in trades) / RATE
    assert engine.cash_sol - Decimal("0.2") == pytest.approx(effect, abs=Decimal("1e-12"))


def test_equity_counts_cash_deposit_and_marked_positions():
    engine = make_engine(account_deposit_sol=0.00149)
    run_until = [snap(at=0), snap(at=5), snap(at=10, price="1.05")]
    for s in run_until:
        engine.process(s)
    assert engine.equity_sol() == pytest.approx(
        Decimal("0.2") - Decimal("0.025") + Decimal("0.025") * Decimal("1.05"), abs=Decimal("0.0001"),
    )


def test_two_rugs_halt_the_engine_and_block_later_entries():
    engine = make_engine(operator_rug_rate=1)
    trades = run(engine, [snap(p, 0) for p in "abc"] + [snap(p, 5) for p in "abc"])
    assert len([t for t in trades if t.side == "buy" and t.status == "filled"]) == 2
    assert set(reasons(trades)) == {"halted"}
    assert engine.halted
    assert engine.halted_at == snap("b", 5).received_timestamp


def test_after_the_halt_sellable_positions_are_liquidated():
    engine = make_engine(halt_drawdown=0.01, plan_stop_pct=90)
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.80"), snap(at=20, price="0.80")])
    assert engine.halted
    assert only(trades, "sell", "filled").reason == "halt_liquidation"


def test_unsellable_positions_are_marked_at_zero_at_the_end():
    engine = make_engine(operator_rug_rate=1, halt_drawdown=0.9)
    trades = run(engine, [snap(at=0), snap(at=5)])
    mark = only(trades, "mark")
    assert (mark.reason, mark.usd_amount) == ("unsellable_at_end", Decimal(0))


def test_equity_values_all_positions_at_one_current_rate_without_side_effects():
    cut = snap(at=10).received_timestamp
    engine = make_engine(sol_usd=lambda s: Decimal(100) if s.received_timestamp < cut else Decimal(200))
    for s in [snap("a", 0), snap("a", 5), snap("b", 10)]:
        engine.process(s)
    assert engine._last_rate == Decimal(200)
    engine._last_rate = Decimal(200)
    expected = engine.cash_sol + engine.locked_sol + Decimal("2.5") / Decimal(200)
    assert engine.equity_sol() == pytest.approx(expected, abs=Decimal("0.0001"))
    assert engine._last_rate == Decimal(200)


def test_same_input_gives_the_same_trades_and_cash():
    def once():
        engine = make_engine(operator_rug_rate=0.3, seed=7)
        sequence = [snap(p, t, price=price) for t, price in [(0, "1"), (5, "1"), (10, "1.2"), (20, "1.1"), (30, "0.8")]
                    for p in ("a", "b", "c")]
        run(engine, sequence)
        return [t.model_dump() for t in engine.trades], engine.cash_sol, engine.locked_sol

    assert once() == once()
