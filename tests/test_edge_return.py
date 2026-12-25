from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from edge_position_helpers import FakeSeries, make_params, row
from memecoin_helpers import NOW
from slot_helpers import BASE

from prediction_engine.memecoin.edge.position import evaluate_position, position_return
from prediction_engine.memecoin.edge.stats import CENSOR_WINDOW, is_censored
from prediction_engine.memecoin.edge.types import PositionStatus
from prediction_engine.memecoin.edge.unseen import evaluate_with_unseen

D = Decimal


def closed(prices=("1.00", "1.00", "1.60", "1.60"), **overrides):
    params = make_params(network_fee_sol=0.0002, account_deposit_sol=0.00149, dex_fee_rate=0.005, **overrides)
    rows = [row(k, p) for k, p in enumerate(prices)]
    result = evaluate_position(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", params)
    assert result.status is PositionStatus.CLOSED
    return result


def test_without_rug_the_return_is_the_sol_return_and_the_deposit_comes_back():
    result = closed()
    assert position_return(result, rugged=False) == result.ret
    assert result.ret == result.pnl_sol / result.size_sol
    # a normal close nets the deposit to zero: only sells, the network fee on each leg and the entry are in the pnl
    sold = sum(leg.usd_net / leg.sol_usd - leg.network_sol for leg in result.legs if leg.side == "sell")
    assert result.pnl_sol == sold - D("0.025") - D("0.0002")


def test_a_rug_replaces_the_return_with_the_total_loss_including_the_deposit():
    result = closed()
    rugged = position_return(result, rugged=True)
    assert rugged == result.ret_if_rugged == -(D("0.025") + D("0.0002") + D("0.00149")) / D("0.025")
    assert rugged < result.ret


def test_the_multiplier_only_raises_costs_and_the_rug_ignores_it():
    result = closed()
    base = position_return(result, rugged=False)
    extra = (result.cost_fee_sol + result.cost_network_sol + result.cost_impact_sol) / result.size_sol
    assert extra > 0
    assert position_return(result, rugged=False, cost_multiplier=D("1.5")) == base - D("0.5") * extra
    assert position_return(result, rugged=False, cost_multiplier=D(1)) == base
    assert position_return(result, rugged=False, cost_multiplier=D("1.5")) < base
    assert position_return(result, rugged=True, cost_multiplier=D("1.5")) == result.ret_if_rugged


def test_the_multiplier_does_not_touch_the_deposit_or_the_unseen_surcharge():
    # unseen total loss: the deposit stays lost, only the leg costs are scaled
    params = make_params(network_fee_sol=0.0002, account_deposit_sol=0.00149)
    rows = [row(0), row(1), row(2, "1.00", "1000"), row(290)]
    result = evaluate_with_unseen(FakeSeries(rows), "pool-1", BASE, NOW, "breakout_24h", params)
    assert result.ret == result.ret_if_rugged
    scaled = position_return(result, rugged=False, cost_multiplier=D("1.5"))
    costs = result.cost_fee_sol + result.cost_network_sol + result.cost_impact_sol
    assert result.cost_network_sol == D("0.0002") and scaled == result.ret - D("0.5") * costs / result.size_sol


@pytest.mark.parametrize("rugged", [False, True])
def test_a_position_without_a_return_gives_none(rugged):
    params = make_params()
    rejected = evaluate_position(FakeSeries([row(0)]), "pool-1", BASE, NOW, "breakout_24h", params)
    assert rejected.status is PositionStatus.REJECTED and position_return(rejected, rugged=rugged) is None
    open_ = evaluate_position(FakeSeries([row(0), row(1)]), "pool-1", BASE, NOW, "breakout_24h", params)
    assert open_.status is PositionStatus.OPEN_AT_END and position_return(open_, rugged=rugged) is None


def test_censorship_at_the_exact_48_hour_edge():
    end = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
    edge = end - timedelta(hours=48)
    assert CENSOR_WINDOW == timedelta(hours=48)
    assert is_censored(edge, end) is False                              # entry == end - 48 h still counts
    assert is_censored(edge + timedelta(microseconds=1), end) is True
    assert is_censored(edge - timedelta(microseconds=1), end) is False
    assert is_censored(end, end) is True and is_censored(end + timedelta(hours=1), end) is True
