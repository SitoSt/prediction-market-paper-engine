"""Parity harness (plan D, task 8): run `MemeEngineV2` and the offline evaluator on the same series and compare.

The engine side gets one `PoolSnapshot` per series row and a test strategy that emits `Enter` on the decision row;
the evaluator side gets the same rows through `FakeSeries`. Trades are compared field by field and exactly; the pnl
is compared exactly against the council formula applied to the engine's trades, and against the engine's own cash
within 1e-20 (the engine accumulates its cash in a 28-digit context starting from 0.2, so its last digits differ).
"""

from __future__ import annotations

from decimal import Decimal

from edge_position_helpers import FakeSeries, make_params
from memecoin_helpers import NOW, make_snapshot
from slot_helpers import BASE

from prediction_engine.memecoin.edge.position import evaluate_position
from prediction_engine.memecoin.edge.types import PositionStatus
from prediction_engine.memecoin.engine_v2 import MemeEngineV2
from prediction_engine.memecoin.models import usd
from prediction_engine.memecoin.strategy import Enter

D = Decimal
TOLERANCE = D("1e-20")


class EnterAt:
    """Test strategy: emits one `Enter` on the snapshot received at `at`, whatever the positions."""

    name = "enter_at"
    version = "1"

    def __init__(self, at, reason):
        self._at, self._reason = at, reason

    def on_snapshot(self, snapshot, positions):
        return [Enter(D(0), self._reason)] if snapshot.received_timestamp == self._at else []


def snapshots_of(rows):
    return [
        make_snapshot(
            pool=r.pool_address, at=(r.received_at - NOW).total_seconds(), price=str(r.price_usd),
            liquidity=str(r.liquidity_usd), token=r.mint,
        )
        for r in rows
    ]


def run_engine(rows, decided_at, reason, params):
    rates = {r.received_at: r.sol_usd for r in rows}
    engine = MemeEngineV2(
        params.settings, EnterAt(decided_at, reason), run_id="r", sol_usd=lambda s: rates[s.received_timestamp],
    )
    for snapshot in snapshots_of(rows):
        engine.process(snapshot)
    engine.finish()
    return engine


def _impact_sol(leg, trade, row_by_slot, params):
    """The evaluator's derived impact component (resolution R5) recomputed from the engine trade's impact fraction."""
    i = trade.impact
    if leg.side == "buy":
        swap_in = leg.usd_net * (1 - params.sim.dex_fee_rate)
        return swap_in * i / (1 + i) / leg.sol_usd
    return leg.quantity * row_by_slot[leg.slot].price_usd * i / leg.sol_usd


def assert_parity(rows, k, *, reason="breakout_24h", pool="pool-1", rug_mode="entry", **overrides):
    """Decide on the series row of slot BASE + k and compare the engine with the evaluator. Returns both."""
    params = make_params(rug_mode=rug_mode, **overrides)
    row_by_slot = {r.slot: r for r in rows}
    decided_at = row_by_slot[BASE + k].received_at
    engine = run_engine(rows, decided_at, reason, params)
    result = evaluate_position(FakeSeries(rows), pool, BASE + k, decided_at, reason, params)
    trades = [t for t in engine.trades if t.side != "mark"]
    buy = trades[0]
    assert buy.side == "buy"
    if result.status is PositionStatus.REJECTED:
        expected = "session_ended_before_execution" if result.reject_reason == "no_entry" else result.reject_reason
        assert (len(trades), buy.status, buy.reason) == (1, "rejected", expected)
        assert engine.positions == () and result.legs == ()
        return result, engine
    assert buy.status == "filled" and (buy.reason, buy.decided_at) == (reason, decided_at)
    filled = [t for t in trades[1:] if t.status == "filled"]
    legs = result.legs
    assert [t.side for t in filled] == ["sell"] * len(filled)
    assert len(filled) == len(legs) - 1
    for trade, leg in zip([buy, *filled], legs, strict=True):
        assert trade.reason == leg.reason and trade.executed_at == leg.at
        assert (trade.quantity, trade.usd_amount) == (leg.quantity, leg.usd_net)
        assert trade.fee_usd == leg.fee_usd and trade.network_fee_usd == leg.network_sol * leg.sol_usd
        assert engine.sol_usd_by_trade[trade.trade_id] == leg.sol_usd
        assert leg.fee_sol == trade.fee_usd / leg.sol_usd
        assert leg.network_sol == usd(params.settings.network_fee_sol)
        assert leg.impact_sol == _impact_sol(leg, trade, row_by_slot, params)
        assert trade.price_usd == (result.entry_price_usd if leg.side == "buy" else leg.usd_net / leg.quantity)
    assert (result.entry_slot, result.entry_at) == (BASE + int((buy.executed_at - NOW).total_seconds() // 300), buy.executed_at)
    capital, size = usd(params.settings.capital_sol), usd(params.settings.entry_size_sol)
    stuck = [t for t in trades[1:] if t.status == "rejected" and t.reason == "unsellable"]
    if result.status is PositionStatus.OPEN_AT_END:
        assert len(engine.positions) == 1 and result.pnl_sol is None and not stuck
        return result, engine
    sold = sum((t.usd_amount / engine.sol_usd_by_trade[t.trade_id] - usd(params.settings.network_fee_sol) for t in filled), D(0))
    expected_pnl = sold - size - usd(params.settings.network_fee_sol)
    if stuck:
        assert result.reasons == ("unsellable",) and len(engine.positions) == 1 and engine.positions[0].stuck
        expected_pnl -= usd(params.settings.account_deposit_sol)
    else:
        assert engine.positions == () and [t.reason for t in filled] == list(result.reasons)
    assert result.pnl_sol == expected_pnl
    assert abs(engine.cash_sol - capital - result.pnl_sol) < TOLERANCE
    assert result.exit_at == (stuck[0].executed_at if stuck else filled[-1].executed_at)
    return result, engine
