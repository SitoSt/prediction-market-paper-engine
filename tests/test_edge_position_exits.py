from datetime import timedelta
from decimal import Decimal

import pytest
from edge_position_helpers import FakeSeries, make_params, row
from memecoin_helpers import NOW
from slot_helpers import BASE

from prediction_engine.memecoin.edge.position import (
    OpenTail,
    close_open,
    evaluate_position,
    sell_leg,
    snapshot_of,
    walk_position,
)
from prediction_engine.memecoin.edge.types import PositionStatus
from prediction_engine.memecoin.simulator import quote_buy, quote_sell

D = Decimal


def run(prices, *, decided_k=0, entry_k=1, **overrides):
    """Rows k = 0.. with the given prices; the signal is decided on row 0 and the position enters on row 1."""
    rows = [row(k, price) for k, price in enumerate(prices)]
    params = make_params(**overrides)
    return evaluate_position(FakeSeries(rows), "pool-1", BASE + decided_k, NOW, "breakout_24h", params), params


def test_stop_loss_sells_on_the_row_after_the_trigger_at_the_snapshot_price():
    result, params = run(["1.00", "1.00", "0.89", "0.80"], dex_fee_rate=0.005)
    assert result.status is PositionStatus.CLOSED and result.reasons == ("stop_loss",)
    assert result.exit_at == NOW + timedelta(seconds=900) and result.entry_slot == BASE + 1
    sell = result.legs[-1]
    assert (sell.side, sell.reason, sell.slot) == ("sell", "stop_loss", BASE + 3)
    # gap through the stop: the fill is at the 0.80 row, below the 0.9 level, so the cap does not bind
    assert sell.usd_net == quote_sell(snapshot_of(row(3, "0.80")), sell.quantity, params.sim).usd_amount
    assert "stop_gap" in result.flags and "capped_stop" not in result.flags


def test_a_stop_that_recovers_before_its_fill_is_capped_at_the_level():
    result, _ = run(["1.00", "1.00", "0.89", "0.97"], dex_fee_rate=0.005)
    level = result.entry_price_usd * D("0.9")
    sell = result.legs[-1]
    assert sell.usd_net == sell.quantity * level * (1 - D("0.005"))
    assert "capped_stop" in result.flags and "stop_gap" not in result.flags


def test_partial_then_trailing_stop():
    # 1.16 asks for the partial, the 1.20 row fills it and also moves the peak; 1.07 breaches the 10 % trail
    result, _ = run(["1.00", "1.00", "1.16", "1.20", "1.07", "1.10"])
    assert result.reasons == ("partial", "trailing_stop") and "partial" in result.flags
    partial, trailing = result.legs[1], result.legs[2]
    assert partial.quantity == result.legs[0].quantity * D("0.5")
    assert partial.slot == BASE + 3 and trailing.slot == BASE + 5
    assert trailing.quantity == result.legs[0].quantity - partial.quantity


def test_partial_then_break_even_stop_wins_over_the_trail():
    result, _ = run(["1.00", "1.00", "1.16", "1.16", "0.99", "0.99"])
    assert result.reasons == ("partial", "break_even_stop")


def test_the_cap_exits_everything_at_once():
    result, _ = run(["1.00", "1.00", "1.60", "1.55"])
    assert result.reasons == ("cap",) and len(result.legs) == 2
    # the engine multiplies the held quantity by the fraction 1 under the 28-digit context, so it is rounded too
    assert result.legs[1].quantity == result.legs[0].quantity * 1 != result.legs[0].quantity


def test_max_hold_without_and_after_a_partial():
    plain, _ = run(["1.00"] * 9, plan_max_hold_seconds=1200)
    assert plain.reasons == ("max_hold",) and plain.legs[-1].slot == BASE + 6   # entry at 300 s, due at 1500, fill 1800
    after, _ = run(
        ["1.00", "1.00", "1.16"] + ["1.16"] * 8, plan_max_hold_seconds=1200, plan_max_hold_after_partial_seconds=1800,
    )
    assert after.reasons == ("partial", "max_hold") and after.legs[-1].slot == BASE + 8


def test_a_row_before_the_sell_is_due_is_ignored_and_a_row_exactly_at_due_fills():
    # the stop is decided on a row 100 s into its slot; the next row is 200 s later, so a 250 s latency makes it too
    # early: it must not move the peak or fill anything. With a 200 s latency the same row is exactly due and fills.
    rows = [row(0), row(1), row(2, "0.80", offset=100), row(3, "5.00"), row(4, "0.70")]
    late = evaluate_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", make_params(latency_seconds=250))
    exact = evaluate_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", make_params(latency_seconds=200))
    assert late.reasons == ("stop_loss",) and late.legs[-1].slot == BASE + 4
    assert exact.reasons == ("stop_loss",) and exact.legs[-1].slot == BASE + 3


def test_the_series_ending_with_a_pending_exit_reports_the_open_tail():
    rows = [row(k, p) for k, p in enumerate(["1.00", "1.00", "0.80"])]
    walk = walk_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", make_params())
    assert walk.result.status is PositionStatus.OPEN_AT_END and "end_of_range" in walk.result.flags
    assert (walk.result.pnl_sol, walk.result.ret, walk.result.exit_at) == (None, None, None)
    tail = walk.tail
    assert isinstance(tail, OpenTail) and tail.next_row is None and tail.pending_reason == "stop_loss"
    assert tail.last_row.slot == BASE + 2 and tail.quantity == walk.result.legs[0].quantity
    assert tail.entry_liquidity_usd == D(100000) and tail.rate == D(100) and not tail.partial_done


def test_a_gap_of_gap_slots_reports_unseen_gap_and_does_not_process_the_late_row():
    rows = [row(0), row(1), row(1 + 288, "0.10")]
    walk = walk_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", make_params())
    assert "unseen_gap" in walk.result.flags and walk.result.status is PositionStatus.OPEN_AT_END
    assert walk.tail.last_row.slot == BASE + 1 and walk.tail.next_row.slot == BASE + 289
    assert len(walk.result.legs) == 1


def test_one_slot_less_than_the_gap_is_processed_normally():
    rows = [row(0), row(1), row(1 + 287, "0.10")]
    walk = walk_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", make_params())
    assert walk.result.status is PositionStatus.OPEN_AT_END and "unseen_gap" not in walk.result.flags
    assert walk.tail.pending_reason == "stop_loss" and walk.tail.last_row.slot == BASE + 288


def test_pool_rug_mode_sticks_the_position_on_its_first_sell_and_loses_the_deposit():
    rows = [row(k, p) for k, p in enumerate(["1.00", "1.00", "0.80", "0.80"])]
    params = make_params(
        rug_mode="pool", operator_rug_rate=1, network_fee_sol=0.0002, account_deposit_sol=0.00149,
    )
    result = evaluate_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", params)
    assert result.status is PositionStatus.CLOSED and result.reasons == ("unsellable",)
    assert "rug_pool" in result.flags and len(result.legs) == 1 and result.exit_at == NOW + timedelta(seconds=900)
    assert result.ret == result.ret_if_rugged


def test_costs_and_pnl_of_a_full_cycle_with_all_the_fees():
    result, params = run(
        ["1.00", "1.00", "1.60", "1.60"], dex_fee_rate=0.005, network_fee_sol=0.0002, account_deposit_sol=0.00149,
    )
    buy, sell = result.legs
    assert result.pnl_sol == sell.usd_net / 100 - D("0.0002") - D("0.025") - D("0.0002")
    assert result.ret == result.pnl_sol / D("0.025")
    assert result.cost_network_sol == D("0.0004")
    assert result.cost_fee_sol == buy.fee_sol + sell.fee_sol
    swap_in = buy.usd_net * (1 - D("0.005"))
    sale = quote_sell(snapshot_of(row(3, "1.60")), sell.quantity, params.sim)
    buy_impact = quote_buy(snapshot_of(row(1, "1.00")), D("0.025") * 100, params.sim).impact
    assert sell.impact_sol == sell.quantity * D("1.60") * sale.impact / 100
    assert buy.impact_sol == swap_in * buy_impact / (1 + buy_impact) / 100
    assert result.cost_impact_sol == buy.impact_sol + sell.impact_sol


def test_the_rate_of_a_sell_falls_back_to_the_last_valid_one():
    rows = [row(0), row(1), row(2, "1.60", rate="120"), row(3, "1.60", rate="0")]
    result = evaluate_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", make_params())
    assert result.legs[-1].sol_usd == D(120) and "rate_fallback" in result.flags


@pytest.mark.parametrize("lost", [False, True])
def test_close_open_recomputes_the_totals_for_the_unseen_rule(lost):
    rows = [row(0), row(1)]
    params = make_params(network_fee_sol=0.0002, account_deposit_sol=0.00149, dex_fee_rate=0.005)
    walk = walk_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", params)
    tail = walk.tail
    sale = quote_sell(snapshot_of(tail.last_row), tail.quantity, params.sim)
    leg = None if lost else sell_leg(tail.last_row, tail.quantity, sale, sale.usd_amount, tail.rate, "unverified_close", params)
    closed = close_open(
        walk.result, params, reason="unverified_loss" if lost else "unverified_close", exit_at=tail.last_row.received_at,
        extra_leg=leg, deposit_lost=lost, flags=["unseen_total_loss" if lost else "unseen_surcharge"],
    )
    assert closed.status is PositionStatus.CLOSED and closed.reasons[-1].startswith("unverified")
    if lost:
        assert closed.ret == closed.ret_if_rugged
    else:
        assert closed.pnl_sol == sale.usd_amount / 100 - D("0.0002") - D("0.025") - D("0.0002")
