import pytest
from pydantic import ValidationError

from prediction_engine.config import MemecoinSettings


def test_v2_defaults_are_the_amendment_2_values():
    s = MemecoinSettings()
    assert (s.plan_stop_pct, s.plan_partial_at_pct, s.plan_partial_fraction) == (10, 15, 0.5)
    assert (s.plan_trailing_pct, s.plan_cap_pct) == (10, 50)
    assert (s.plan_max_hold_seconds, s.plan_max_hold_after_partial_seconds) == (86400, 172800)
    assert s.reentry_cooldown_seconds == 86400
    assert s.entry_max_price_deviation == 0.05
    assert (s.capital_sol, s.entry_size_sol, s.cash_reserve_sol) == (0.2, 0.025, 0.08)
    assert (s.max_open_risk_fraction, s.price_gap_loss_fraction) == (0.5, 0.5)
    assert (s.max_size_liquidity_fraction, s.halt_drawdown) == (0.01, 0.2)
    assert (s.network_fee_sol, s.account_deposit_sol) == (0.0002, 0.00149)
    assert s.operator_rug_rate == 0.02


def test_v1_settings_are_unchanged():
    s = MemecoinSettings()
    assert (s.max_open_positions, s.take_profit_pct, s.stop_loss_pct, s.order_usd) == (3, 50, 20, 10)


@pytest.mark.parametrize("overrides", [
    {"plan_cap_pct": 15, "plan_partial_at_pct": 15},
    {"entry_size_sol": 0.3, "capital_sol": 0.2},
    {"cash_reserve_sol": 0.2, "capital_sol": 0.2},
    {"plan_max_hold_seconds": 7200, "plan_max_hold_after_partial_seconds": 3600},
])
def test_inconsistent_v2_settings_are_rejected(overrides):
    with pytest.raises(ValidationError):
        MemecoinSettings(**overrides)
