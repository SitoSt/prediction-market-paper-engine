from datetime import timedelta
from decimal import Decimal

import pytest
from edge_position_helpers import FakeSeries, make_params, row
from memecoin_helpers import NOW
from slot_helpers import BASE

from prediction_engine.memecoin.edge.position import (
    evaluate_position,
    snapshot_of,
    walk_position,
)
from prediction_engine.memecoin.edge.types import PositionStatus, UnseenPolicy
from prediction_engine.memecoin.edge.unseen import (
    UNSEEN_FLAGS,
    evaluate_with_unseen,
    is_unseen,
    unseen_form,
)
from prediction_engine.memecoin.simulator import quote_sell

D = Decimal
NETWORK_FEE = 0.0002
DEPOSIT = 0.00149


def costed(**overrides):
    return make_params(
        network_fee_sol=NETWORK_FEE, account_deposit_sol=DEPOSIT, dex_fee_rate=0.005, **overrides
    )


def run(rows, params):
    return evaluate_with_unseen(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", params)


def gap_rows(*, last_liquidity="100000", last_price="1.00", gap=288):
    """Decision row 0, entry row 1 (liquidity 100 000), a last quiet row 2, then silence for `gap` slots."""
    return [row(0), row(1), row(2, last_price, last_liquidity), row(2 + gap, "0.10")]


def test_a_healthy_gap_closes_at_the_last_price_minus_the_surcharge_and_recovers_the_deposit():
    params = costed()
    result = run(gap_rows(), params)
    walk = walk_position(FakeSeries(gap_rows()), "pool-1", BASE, NOW, "breakout_24h", params)
    tail = walk.tail
    sale = quote_sell(snapshot_of(tail.last_row), tail.quantity, params.sim)
    cap = tail.quantity * D("1.00") * D("0.70") * (1 - params.sim.dex_fee_rate)
    proceeds = min(sale.usd_amount, cap)
    assert result.status is PositionStatus.CLOSED and result.reasons[-1] == "unverified_close"
    assert result.flags >= {"unseen_gap", "unseen_surcharge"} and "unseen_total_loss" not in result.flags
    assert result.legs[-1].reason == "unverified_close" and result.legs[-1].usd_net == proceeds == cap
    assert result.pnl_sol == proceeds / 100 - D(str(NETWORK_FEE)) - D("0.025") - D(str(NETWORK_FEE))
    assert result.ret > result.ret_if_rugged and unseen_form(result) == "surcharge"


def test_the_close_is_declared_when_the_silence_reaches_the_gap_and_never_after_the_late_row():
    result = run(gap_rows(), make_params())
    last = NOW + timedelta(seconds=2 * 300)
    assert result.exit_at == last + timedelta(seconds=288 * 300)
    late = run([row(0), row(1), row(2), row(2 + 300, "0.10")], make_params())
    assert late.exit_at == last + timedelta(seconds=288 * 300)


def test_the_close_never_beats_the_level_cap_of_the_quote():
    # a thin pool: the quote itself is below the surcharge cap, so the quote rules
    params = make_params()
    thin = [row(0), row(1), row(2, "1.00", "60000"), row(290, "0.10")]
    result = run(thin, params)
    tail = walk_position(FakeSeries(thin), "pool-1", BASE, NOW, "breakout_24h", params).tail
    sale = quote_sell(snapshot_of(tail.last_row), tail.quantity, params.sim)
    assert result.legs[-1].usd_net == min(sale.usd_amount, tail.quantity * D("0.70"))


@pytest.mark.parametrize(
    "entry_liquidity,last_liquidity",
    [
        ("100000", "49999"),    # below half of the entry (and below the 50 000 floor)
        ("100000", "50000"),    # exactly half of the entry and exactly the floor: healthy (control below)
        ("200000", "99999"),    # above the floor, below half of the entry
        ("60000", "49999"),     # above half of the entry, below the floor
    ],
)
def test_liquidity_conditions(entry_liquidity, last_liquidity):
    rows = [row(0, liquidity=entry_liquidity), row(1, liquidity=entry_liquidity),
            row(2, "1.00", last_liquidity), row(290, "0.10")]
    result = run(rows, make_params())
    healthy = D(last_liquidity) >= D(entry_liquidity) / 2 and D(last_liquidity) >= 50000
    assert unseen_form(result) == ("surcharge" if healthy else "total_loss")


def test_the_exact_boundaries_are_healthy():
    rows = [row(0, liquidity="100000"), row(1, liquidity="100000"), row(2, "1.00", "50000"), row(290, "0.10")]
    assert unseen_form(run(rows, make_params())) == "surcharge"


def test_an_unhealthy_gap_is_a_total_loss_and_the_deposit_is_lost():
    params = costed()
    result = run(gap_rows(last_liquidity="10000"), params)
    assert result.status is PositionStatus.CLOSED and result.reasons[-1] == "unverified_loss"
    assert result.flags >= {"unseen_gap", "unseen_total_loss"} and "unseen_surcharge" not in result.flags
    assert result.ret == result.ret_if_rugged and result.legs[-1].side == "buy"
    assert unseen_form(result) == "total_loss"


def test_the_sell_impact_condition_alone_makes_it_unhealthy():
    # liquidity is healthy on both counts; only the threshold on the sell impact (about 0.005 %) is moved
    rows = gap_rows()
    params = make_params()
    tail = walk_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", params).tail
    impact = quote_sell(snapshot_of(tail.last_row), tail.quantity, params.sim).impact
    assert D("0.00001") < impact < D("0.0001")
    tight = make_params(unseen=UnseenPolicy(healthy_max_sell_impact=D("0.00001")))
    loose = make_params(unseen=UnseenPolicy(healthy_max_sell_impact=D("0.0001")))
    exact = make_params(unseen=UnseenPolicy(healthy_max_sell_impact=impact))
    assert unseen_form(run(rows, tight)) == "total_loss"
    assert unseen_form(run(rows, loose)) == "surcharge"
    assert unseen_form(run(rows, exact)) == "surcharge"      # the limit itself is healthy (<=)


def test_total_loss_mode_ignores_health():
    policy = UnseenPolicy(mode="total_loss")
    result = run(gap_rows(), make_params(unseen=policy))
    assert unseen_form(result) == "total_loss" and result.ret == result.ret_if_rugged


def test_a_custom_surcharge_applies():
    low = run(gap_rows(), make_params(unseen=UnseenPolicy(surcharge=D("0"))))
    high = run(gap_rows(), make_params(unseen=UnseenPolicy(surcharge=D("0.5"))))
    assert low.legs[-1].usd_net > high.legs[-1].usd_net


def test_a_gap_of_exactly_288_slots_is_unseen_and_287_is_processed_normally():
    exact = run(gap_rows(gap=288), make_params())
    assert "unseen_gap" in exact.flags and exact.status is PositionStatus.CLOSED
    near = run(gap_rows(gap=287), make_params())
    # 287 slots later the late row IS processed (its 0.10 price orders a stop that no row fills), so the position
    # reaches the end of the range instead of being closed as a gap
    assert "unseen_gap" not in near.flags and "end_of_range" in near.flags
    walk = walk_position(FakeSeries(gap_rows(gap=287)), "pool-1", BASE, NOW, "breakout_24h", make_params())
    assert walk.tail.last_row.slot == BASE + 289 and walk.tail.pending_reason == "stop_loss"
    assert UNSEEN_FLAGS >= {"unseen_gap"} and is_unseen(exact) and is_unseen(near)


def test_the_end_of_the_range_follows_the_same_rule():
    rows = [row(0), row(1), row(2, "1.00", "100000")]
    healthy = run(rows, make_params())
    assert healthy.flags >= {"end_of_range", "unseen_surcharge"} and "unseen_gap" not in healthy.flags
    assert healthy.exit_at == NOW + timedelta(seconds=2 * 300 + 288 * 300) or healthy.exit_at <= make_params().end_at
    dead = run([row(0), row(1), row(2, "1.00", "1000")], make_params())
    assert dead.flags >= {"end_of_range", "unseen_total_loss"} and unseen_form(dead) == "total_loss"


def test_the_end_of_the_range_close_is_never_after_the_end():
    end = NOW + timedelta(seconds=3 * 300)
    result = run([row(0), row(1), row(2)], make_params(end_at=end))
    assert result.exit_at == end


def test_a_position_closed_by_the_plan_or_rejected_is_returned_untouched():
    rows = [row(k, p) for k, p in enumerate(["1.00", "1.00", "0.80", "0.80"])]
    plain = evaluate_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", make_params())
    assert run(rows, make_params()) == plain and unseen_form(plain) is None
    rejected = run([row(0)], make_params())
    assert rejected.status is PositionStatus.REJECTED and unseen_form(rejected) is None


def test_a_pending_exit_at_the_start_of_the_gap_is_replaced_by_the_unseen_close():
    rows = [row(0), row(1), row(2, "0.80"), row(300, "0.10")]
    result = run(rows, make_params())
    assert result.reasons[-1] == "unverified_close" and result.flags >= {"unseen_gap", "unseen_surcharge"}


def test_a_partial_already_sold_is_kept_and_only_the_rest_is_closed():
    rows = [row(0), row(1), row(2, "1.20"), row(3, "1.20"), row(4, "1.20", "100000"), row(300, "0.1")]
    result = run(rows, make_params())
    sells = [leg for leg in result.legs if leg.side == "sell"]
    assert result.reasons[:1] == ("partial",) and len(sells) == 2 and sells[-1].reason == "unverified_close"
    assert sells[-1].quantity < result.legs[0].quantity


def test_the_pool_rug_mode_loses_the_deposit_like_the_engine_does():
    params = make_params(rug_mode="pool", operator_rug_rate=1)
    result = run(gap_rows(), params)
    assert unseen_form(result) == "total_loss" and result.ret == result.ret_if_rugged
