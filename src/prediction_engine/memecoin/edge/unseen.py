"""Unseen positions of the offline evaluation (plan D, council section 8).

Contract: `evaluate_with_unseen` walks a position with `walk_position` and, when the series leaves it open (a silence of
`gap_slots` slots or the end of the range), closes it with `close_open`. The SAME function serves the signal arm and
the shadows. Only the series is used: there is no `watch_state` offline.

Healthy liquidity = last liquidity >= `healthy_min_entry_fraction` of the entry's AND >= `healthy_min_liquidity_usd`
AND sell impact <= `healthy_max_sell_impact`. Mode `surcharge`: healthy -> one last sale at the last price minus the
surcharge, capped by `quote_sell` (the formula of `MemeEngineV2.close_unverified`), deposit recovered; not healthy ->
total loss, deposit lost. Mode `total_loss`: always the latter.

The report needs three views from one result: total loss (`unseen_total_loss`), recovered value (`unseen_surcharge`),
and excluded (drop every result with `is_unseen`). The cause stays in `unseen_gap` or `end_of_range`. The close is
dated when the silence reaches `gap_slots` (never after the late row or the end of the range).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from ..simulator import is_unsellable, quote_sell
from ..slots import SLOT
from .position import (
    NETWORK,
    OpenTail,
    PositionSeries,
    close_open,
    sell_leg,
    snapshot_of,
    walk_position,
)
from .types import EvalParams, PositionResult

ONE = Decimal(1)
UNSEEN_FLAGS = frozenset({"unseen_gap", "end_of_range", "unseen_surcharge", "unseen_total_loss"})


def is_unseen(result: PositionResult) -> bool:
    """True when the position was closed by the unseen rule (for the report's "excluded" view)."""
    return bool(result.flags & UNSEEN_FLAGS)


def unseen_form(result: PositionResult) -> str | None:
    """"total_loss", "surcharge" or None when the position was not closed by the unseen rule."""
    if "unseen_total_loss" in result.flags:
        return "total_loss"
    if "unseen_surcharge" in result.flags:
        return "surcharge"
    return None


def _is_healthy(tail: OpenTail, params: EvalParams) -> bool:
    policy = params.unseen
    last = tail.last_row
    if last.liquidity_usd < tail.entry_liquidity_usd * policy.healthy_min_entry_fraction:
        return False
    if last.liquidity_usd < policy.healthy_min_liquidity_usd:
        return False
    impact = quote_sell(snapshot_of(last), tail.quantity, params.sim).impact
    return impact is not None and impact <= policy.healthy_max_sell_impact


def _declared_at(tail: OpenTail, params: EvalParams) -> datetime:
    due = tail.last_row.received_at + timedelta(seconds=params.unseen.gap_slots * SLOT.total_seconds())
    limit = tail.next_row.received_at if tail.next_row is not None else params.end_at
    return min(due, limit)


def resolve_unseen(result: PositionResult, tail: OpenTail, params: EvalParams) -> PositionResult:
    """Close an open `result` by the unseen rule."""
    exit_at = _declared_at(tail, params)
    pool_rug = params.rug_mode == "pool" and is_unsellable(NETWORK, tail.last_row.pool_address, params.sim)
    if params.unseen.mode == "surcharge" and not pool_rug and _is_healthy(tail, params):
        last = tail.last_row
        sale = quote_sell(snapshot_of(last), tail.quantity, params.sim)
        cap = tail.quantity * last.price_usd * (ONE - params.unseen.surcharge) * (ONE - params.sim.dex_fee_rate)
        leg = sell_leg(last, tail.quantity, sale, min(sale.usd_amount, cap), tail.rate, "unverified_close", params)
        return close_open(
            result, params, reason="unverified_close", exit_at=exit_at, extra_leg=leg, flags=("unseen_surcharge",)
        )
    return close_open(
        result, params, reason="unverified_loss", exit_at=exit_at, deposit_lost=True, flags=("unseen_total_loss",)
    )


def evaluate_with_unseen(
    series: PositionSeries, pool_address: str, signal_slot: int, decided_at: datetime, reason: str, params: EvalParams,
) -> PositionResult:
    walk = walk_position(series, pool_address, signal_slot, decided_at, reason, params)
    if walk.tail is None:
        return walk.result
    return resolve_unseen(walk.result, walk.tail, params)
