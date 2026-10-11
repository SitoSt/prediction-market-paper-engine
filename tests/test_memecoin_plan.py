from datetime import UTC, datetime, timedelta
from decimal import Decimal

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.plan import PlanState, build_plan, evaluate_plan

T0 = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
ENTRY = Decimal("1.00")


def plan_and_state():
    plan = build_plan(ENTRY, T0, MemecoinSettings())
    return plan, PlanState(peak_price_usd=ENTRY)


def decide(price, *, state=None, seconds=60):
    plan, fresh = plan_and_state()
    state = state or fresh
    state.observe(Decimal(price))
    return evaluate_plan(plan, state, Decimal(price), T0 + timedelta(seconds=seconds))


def test_plan_levels_come_from_the_actual_fill():
    plan, _ = plan_and_state()
    assert plan.stop_price_usd == Decimal("0.90")
    assert plan.partial_price_usd == Decimal("1.15")
    assert plan.cap_price_usd == Decimal("1.50")
    assert plan.partial_fraction == Decimal("0.5")
    assert plan.trailing_fraction == Decimal("0.10")
    assert plan.max_hold == timedelta(hours=24)
    assert plan.max_hold_after_partial == timedelta(hours=48)


def test_nothing_happens_inside_the_band():
    assert decide("1.05") is None


def test_stop_loss_is_protective_with_its_level():
    exit_ = decide("0.89")
    assert (exit_.kind, exit_.fraction, exit_.level_usd) == ("stop_loss", Decimal(1), Decimal("0.90"))


def test_partial_sells_half_at_the_objective_without_a_floor():
    exit_ = decide("1.16")
    assert (exit_.kind, exit_.fraction, exit_.level_usd) == ("partial", Decimal("0.5"), None)


def test_cap_sells_everything_and_wins_over_the_partial():
    exit_ = decide("1.60")
    assert (exit_.kind, exit_.fraction, exit_.level_usd) == ("cap", Decimal(1), None)


def test_after_the_partial_the_stop_is_break_even():
    plan, state = plan_and_state()
    state.partial_done = True
    state.observe(Decimal("1.20"))
    exit_ = evaluate_plan(plan, state, Decimal("0.99"), T0 + timedelta(hours=1))
    assert (exit_.kind, exit_.level_usd) == ("break_even_stop", ENTRY)


def test_trailing_follows_the_observed_peak():
    plan, state = plan_and_state()
    state.partial_done = True
    state.observe(Decimal("1.30"))
    assert evaluate_plan(plan, state, Decimal("1.18"), T0 + timedelta(hours=1)) is None
    exit_ = evaluate_plan(plan, state, Decimal("1.17"), T0 + timedelta(hours=1))
    assert (exit_.kind, exit_.fraction, exit_.level_usd) == ("trailing_stop", Decimal(1), Decimal("1.170"))


def test_max_hold_is_24h_then_48h_after_the_partial():
    assert decide("1.05", seconds=86399) is None
    assert decide("1.05", seconds=86400).kind == "max_hold"
    plan, state = plan_and_state()
    state.partial_done = True
    state.observe(Decimal("1.20"))
    assert evaluate_plan(plan, state, Decimal("1.19"), T0 + timedelta(hours=47)) is None
    assert evaluate_plan(plan, state, Decimal("1.19"), T0 + timedelta(hours=48)).kind == "max_hold"
