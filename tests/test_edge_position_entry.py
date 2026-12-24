from datetime import timedelta
from decimal import Decimal

import pytest
from edge_position_helpers import FakeSeries, make_params, row
from memecoin_helpers import NOW, make_snapshot
from slot_helpers import BASE

from prediction_engine.memecoin.edge.position import (
    evaluate_position,
    snapshot_of,
    walk_position,
)
from prediction_engine.memecoin.edge.types import PositionStatus
from prediction_engine.memecoin.simulator import quote_buy

DECIDED = NOW


def evaluate(rows, **overrides):
    params = make_params(**overrides)
    return evaluate_position(FakeSeries(rows), "pool-1", BASE, DECIDED, "breakout_24h", params)


def test_entry_fills_on_the_next_slot_with_the_quote_of_that_row():
    params = make_params(dex_fee_rate=0.005)
    rows = [row(0, "1.00"), row(1, "1.02", liquidity="80000")]
    result = evaluate_position(FakeSeries(rows), "pool-1", BASE, DECIDED, "breakout_24h", params)
    expected = quote_buy(make_snapshot(at=300, price="1.02", liquidity="80000"), Decimal("0.025") * 100, params.sim)
    assert result.status is PositionStatus.OPEN_AT_END
    assert result.entry_slot == BASE + 1 and result.entry_at == NOW + timedelta(seconds=300)
    assert result.entry_price_usd == expected.price_usd != Decimal("1.02")     # the quote price, not the snapshot price
    (buy,) = result.legs
    assert (buy.side, buy.reason, buy.slot, buy.quantity) == ("buy", "breakout_24h", BASE + 1, expected.quantity)
    assert (buy.usd_net, buy.fee_usd, buy.sol_usd) == (expected.usd_amount, expected.fee_usd, Decimal(100))
    assert buy.fee_sol == expected.fee_usd / 100 and buy.network_sol == 0


def test_a_row_before_decision_plus_latency_is_skipped():
    # decided 150 s into the slot with 200 s latency: due = 350 s, the next slot's row at 300 s is too early
    rows = [row(0, offset=150), row(1), row(2)]
    params = make_params(latency_seconds=200)
    result = evaluate_position(FakeSeries(rows), "pool-1", BASE, NOW + timedelta(seconds=150), "dip_reversion", params)
    assert result.entry_slot == BASE + 2


def test_entry_exactly_at_the_grace_limit_still_fills_and_one_slot_later_expires():
    on_time = evaluate([row(0), row(2)])               # 600 s <= 5 s + 600 s
    late = evaluate([row(0), row(3)])                  # 900 s > 605 s
    assert on_time.status is PositionStatus.OPEN_AT_END and on_time.entry_slot == BASE + 2
    assert (late.status, late.reject_reason) == (PositionStatus.REJECTED, "no_snapshot_after_latency")


@pytest.mark.parametrize(("rows", "overrides", "reason"), [
    ([row(0, liquidity="200"), row(1)], {}, "size_over_liquidity_cap"),          # 2.5 USD > 1 % of 200
    ([row(0), row(1, "1.0501")], {}, "price_deviation"),
    ([row(0), row(1, "1.05")], {}, None),                                          # exactly 5 % is allowed
    ([row(0, liquidity="100"), row(1, liquidity="100")], {"max_size_liquidity_fraction": 1, "max_slippage": 0.01}, "slippage"),
    ([row(0), row(1, liquidity="0")], {}, "no_liquidity"),
    ([row(0, rate="0"), row(1, rate="0")], {}, "no_sol_price"),
    ([row(0)], {}, "no_entry"),
])
def test_rejections_use_the_engine_codes(rows, overrides, reason):
    result = evaluate(rows, **overrides)
    assert result.reject_reason == reason
    assert (result.status is PositionStatus.REJECTED) == (reason is not None)


def test_a_rejection_carries_no_legs_and_the_constant_rug_loss():
    result = evaluate([row(0), row(1, "2.00")], network_fee_sol=0.0002, account_deposit_sol=0.00149)
    assert result.reject_reason == "price_deviation"
    assert (result.legs, result.pnl_sol, result.ret, result.entry_slot) == ((), None, None, None)
    assert result.size_sol == Decimal("0.025")
    assert result.ret_if_rugged == -(Decimal("0.025") + Decimal("0.0002") + Decimal("0.00149")) / Decimal("0.025")


def test_decision_rate_falls_back_to_the_last_valid_rate_of_the_pool():
    rows = [row(-3, rate="80"), row(-2, rate="0"), row(0, rate="0"), row(1, rate="0")]
    result = evaluate(rows)
    assert result.legs[0].sol_usd == Decimal(80) and "rate_fallback" in result.flags


def test_entry_row_rate_is_its_own_when_valid():
    result = evaluate([row(0, rate="90"), row(1, rate="110")])
    assert result.legs[0].sol_usd == Decimal(110) and "rate_fallback" not in result.flags
    expected = quote_buy(snapshot_of(row(1, rate="110")), Decimal("0.025") * 110, make_params().sim)
    assert result.legs[0].usd_net == Decimal("0.025") * 110 == expected.usd_amount
    assert result.legs[0].quantity == expected.quantity


def test_a_skipped_row_rate_does_not_replace_the_decision_rate():
    # decision at 80, a row skipped for latency at 120, entry row without a rate: the engine keeps the decision's 80
    rows = [row(0, rate="80", offset=150), row(1, rate="120", offset=0), row(2, rate="0")]
    params = make_params(latency_seconds=200)
    result = evaluate_position(FakeSeries(rows), "pool-1", BASE, NOW + timedelta(seconds=150), "dip_reversion", params)
    assert result.entry_slot == BASE + 2
    assert result.legs[0].sol_usd == Decimal(80) and "rate_fallback" in result.flags


def test_a_missing_decision_row_is_no_entry():
    assert evaluate([row(1)]).reject_reason == "no_entry"


@pytest.mark.parametrize("latency", [0, 300, 301])
def test_latency_outside_the_open_slot_interval_is_refused(latency):
    with pytest.raises(ValueError, match="latency_seconds"):
        evaluate([row(0), row(1)], latency_seconds=latency)


def test_rows_at_or_after_the_end_of_the_range_do_not_exist():
    params = make_params(end_at=NOW + timedelta(seconds=300))
    walk = walk_position(FakeSeries([row(0), row(1)]), "pool-1", BASE, DECIDED, "breakout_24h", params)
    assert walk.result.reject_reason == "no_entry" and walk.tail is None


def test_snapshot_of_keeps_price_liquidity_and_time():
    snap = snapshot_of(row(2, "1.5", liquidity="7000"))
    assert (snap.price_usd, snap.liquidity_usd, snap.pool_address) == (Decimal("1.5"), Decimal(7000), "pool-1")
    assert snap.received_timestamp == NOW + timedelta(seconds=600)
