"""Immutable per-position trade plan (operator v2) and its pure exit rules.

The plan is built from the ACTUAL fill price before anything else can happen and never changes. Protective exits
(stop, break-even, trailing) carry the price level they must not beat; objective exits (partial, cap) and the
time exit carry none. Checks are ordered protective first, so one observation never reports a target while a stop
is also breached.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .models import usd

ONE = Decimal(1)
HUNDRED = Decimal(100)


def _pct(value: float) -> Decimal:
    return usd(value) / HUNDRED


@dataclass(frozen=True)
class TradePlan:
    entry_price_usd: Decimal
    opened_at: datetime
    stop_price_usd: Decimal
    partial_price_usd: Decimal
    partial_fraction: Decimal
    trailing_fraction: Decimal
    cap_price_usd: Decimal
    max_hold: timedelta
    max_hold_after_partial: timedelta


@dataclass
class PlanState:
    peak_price_usd: Decimal
    partial_done: bool = False

    def observe(self, price_usd: Decimal) -> None:
        self.peak_price_usd = max(self.peak_price_usd, price_usd)


@dataclass(frozen=True)
class PlanExit:
    kind: str                      # stop_loss | break_even_stop | trailing_stop | cap | partial | max_hold
    fraction: Decimal              # share of the remaining quantity to sell
    level_usd: Decimal | None      # a protective sell never fills above this price; None for objective/time exits


def build_plan(entry_price_usd: Decimal, opened_at: datetime, settings: MemecoinSettings) -> TradePlan:
    return TradePlan(
        entry_price_usd=entry_price_usd,
        opened_at=opened_at,
        stop_price_usd=entry_price_usd * (ONE - _pct(settings.plan_stop_pct)),
        partial_price_usd=entry_price_usd * (ONE + _pct(settings.plan_partial_at_pct)),
        partial_fraction=usd(settings.plan_partial_fraction),
        trailing_fraction=_pct(settings.plan_trailing_pct),
        cap_price_usd=entry_price_usd * (ONE + _pct(settings.plan_cap_pct)),
        max_hold=timedelta(seconds=settings.plan_max_hold_seconds),
        max_hold_after_partial=timedelta(seconds=settings.plan_max_hold_after_partial_seconds),
    )


def evaluate_plan(plan: TradePlan, state: PlanState, price_usd: Decimal, now: datetime) -> PlanExit | None:
    """The exit this observation triggers, if any. The caller updates `state.observe(price)` first."""
    if state.partial_done:
        if price_usd <= plan.entry_price_usd:
            return PlanExit("break_even_stop", ONE, plan.entry_price_usd)
        trail_level = state.peak_price_usd * (ONE - plan.trailing_fraction)
        if price_usd <= trail_level:
            return PlanExit("trailing_stop", ONE, trail_level)
    elif price_usd <= plan.stop_price_usd:
        return PlanExit("stop_loss", ONE, plan.stop_price_usd)
    if price_usd >= plan.cap_price_usd:
        return PlanExit("cap", ONE, None)
    if not state.partial_done and price_usd >= plan.partial_price_usd:
        return PlanExit("partial", plan.partial_fraction, None)
    limit = plan.max_hold_after_partial if state.partial_done else plan.max_hold
    if now - plan.opened_at >= limit:
        return PlanExit("max_hold", ONE, None)
    return None
