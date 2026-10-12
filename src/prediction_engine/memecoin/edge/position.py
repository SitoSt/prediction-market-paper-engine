"""Offline evaluator of one simulated position over a per-pool series (plan D, tasks 6 and 7).

Replicates `MemeEngineV2` for a single pool and one entry, with ONE row per slot (the series keeps the first
row of each (pool, slot)). Pure: no clock, no I/O beyond reading `series`. Arithmetic runs under the GLOBAL decimal
context on purpose (resolution R7): the engine does the same outside the quotes, and the quotes themselves
(`quote_buy` / `quote_sell`) switch to their own 50-digit context. Do not wrap anything here in `localcontext`.

What it consumes from the series (structural, see `PositionSeries`):
- `get(pool_address, slot) -> ObsRow | None`: the decision row of the signal slot;
- `rows_after(pool_address, slot, *, until_slot=None) -> Iterator[ObsRow]`: rows with `row.slot > slot`, ascending.

Hook for the unseen rule (task 9): `walk_position` returns a `PositionWalk`. When the position is still open because
the series ended (`end_of_range`) or because the next row comes `unseen.gap_slots` or more slots after the last one
(`unseen_gap`), `result.status` is `OPEN_AT_END`, `result.pnl_sol`/`ret`/`exit_at` are None, `result.legs` holds the
buy and any executed partial, and `tail` carries everything the unseen rule needs. `evaluate_position` is just
`walk_position(...).result`.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol

from ..models import ZERO, PoolSnapshot, PoolWindow, usd
from ..plan import PlanExit, PlanState, build_plan, evaluate_plan
from ..simulator import Quote, is_unsellable, quote_buy, quote_sell
from .types import EvalParams, LegResult, PositionResult, PositionStatus

if TYPE_CHECKING:
    from .series import ObsRow

ONE = Decimal(1)
NETWORK = "solana"
# How far back the decision looks for a valid SOL/USD rate when its own row has none (the reference goes stale
# after 900 s, so a day of look-back is generous and still one cheap query).
RATE_LOOKBACK_SLOTS = 288
MAX_LATENCY_SECONDS = 300           # the entry must land in a later slot than the decision (spec section 5.2)


class PositionSeries(Protocol):
    def get(self, pool_address: str, slot: int) -> ObsRow | None: ...

    def rows_after(self, pool_address: str, slot: int, *, until_slot: int | None = None) -> Iterator[ObsRow]: ...


@dataclass(frozen=True)
class OpenTail:
    """State of a position left open by the series (input of the unseen rule)."""

    last_row: ObsRow                  # last row the position processed
    next_row: ObsRow | None           # first row after the gap (`unseen_gap`); None when the series ended
    quantity: Decimal                 # tokens still held
    entry_liquidity_usd: Decimal      # liquidity of the entry row (the "healthy" reference)
    rate: Decimal                     # last valid SOL/USD rate seen
    pending_reason: str | None        # exit decided on `last_row` but not yet filled, if any
    partial_done: bool


@dataclass(frozen=True)
class PositionWalk:
    result: PositionResult
    tail: OpenTail | None             # set iff result.status is OPEN_AT_END


def snapshot_of(row: ObsRow) -> PoolSnapshot:
    """A minimal `PoolSnapshot` for the simulator, which only reads price and liquidity."""
    return PoolSnapshot(
        network=NETWORK, pool_address=row.pool_address, token_address=row.mint, name=row.pool_address,
        pool_created_at=row.received_at, price_usd=row.price_usd, liquidity_usd=row.liquidity_usd,
        windows={"h24": PoolWindow(buys=0, sells=0, volume_usd=ZERO, price_change_pct=ZERO)},
        source="series", received_timestamp=row.received_at,
    )


def _money(settings) -> tuple[Decimal, Decimal, Decimal]:
    return usd(settings.entry_size_sol), usd(settings.network_fee_sol), usd(settings.account_deposit_sol)


def buy_leg(row: ObsRow, quote: Quote, rate: Decimal, reason: str, params: EvalParams) -> LegResult:
    _, red, _ = _money(params.settings)
    swap_in = quote.usd_amount * (ONE - params.sim.dex_fee_rate)
    impact = quote.impact or ZERO
    return LegResult(
        side="buy", reason=reason, slot=row.slot, at=row.received_at, quantity=quote.quantity,
        usd_net=quote.usd_amount, sol_usd=rate, fee_usd=quote.fee_usd, fee_sol=quote.fee_usd / rate, network_sol=red,
        impact_sol=swap_in * impact / (ONE + impact) / rate,
    )


def sell_leg(
    row: ObsRow, quantity: Decimal, quote: Quote, proceeds_usd: Decimal, rate: Decimal, reason: str, params: EvalParams,
) -> LegResult:
    """A sell leg. `proceeds_usd` is the amount after the level cap; fee and impact come from the uncapped quote."""
    _, red, _ = _money(params.settings)
    impact = quote.impact or ZERO
    return LegResult(
        side="sell", reason=reason, slot=row.slot, at=row.received_at, quantity=quantity, usd_net=proceeds_usd,
        sol_usd=rate, fee_usd=quote.fee_usd, fee_sol=quote.fee_usd / rate, network_sol=red,
        impact_sol=quantity * row.price_usd * impact / rate,
    )


def assemble_result(
    params: EvalParams, *, status: PositionStatus, legs: tuple[LegResult, ...], reasons: tuple[str, ...],
    entry_slot: int | None, entry_at: datetime | None, entry_price_usd: Decimal | None, exit_at: datetime | None,
    flags: frozenset[str], reject_reason: str | None = None, deposit_lost: bool = False,
) -> PositionResult:
    """Totals of a result from its legs. A CLOSED position's pnl is the no-rug path; the deposit comes back on a
    normal close (it nets to zero) and is lost when `deposit_lost`."""
    size, red, deposit = _money(params.settings)
    fee = network = impact = sold = ZERO
    for leg in legs:
        fee += leg.fee_sol
        network += leg.network_sol
        impact += leg.impact_sol
        if leg.side == "sell":
            sold += leg.usd_net / leg.sol_usd - leg.network_sol
    pnl = ret = None
    if status is PositionStatus.CLOSED:
        pnl = sold - size - red
        if deposit_lost:
            pnl -= deposit
        ret = pnl / size
    return PositionResult(
        status=status, reject_reason=reject_reason, reasons=reasons, entry_slot=entry_slot, entry_at=entry_at,
        entry_price_usd=entry_price_usd, exit_at=exit_at, size_sol=size, pnl_sol=pnl, ret=ret,
        ret_if_rugged=-(size + red + deposit) / size, cost_fee_sol=fee, cost_network_sol=network,
        cost_impact_sol=impact, flags=flags, legs=legs,
    )


def close_open(
    result: PositionResult, params: EvalParams, *, reason: str, exit_at: datetime, extra_leg: LegResult | None = None,
    deposit_lost: bool = False, flags: Iterable[str] = (),
) -> PositionResult:
    """Close an `OPEN_AT_END` result (task 9): optionally append one last sell leg, then recompute the totals."""
    legs = result.legs + ((extra_leg,) if extra_leg is not None else ())
    return assemble_result(
        params, status=PositionStatus.CLOSED, legs=legs, reasons=result.reasons + (reason,), entry_slot=result.entry_slot,
        entry_at=result.entry_at, entry_price_usd=result.entry_price_usd, exit_at=exit_at,
        flags=result.flags | frozenset(flags), deposit_lost=deposit_lost,
    )


def position_return(result: PositionResult, *, rugged: bool, cost_multiplier: Decimal = ONE) -> Decimal | None:
    """SOL return of one entry (task 10): `ret_if_rugged` when the entry rugs (the deposit is lost), else `ret`
    with the legs' costs (DEX fee, network fee, impact) scaled by `cost_multiplier`. None when there is no return
    (rejected, or still open). The multiplier never touches the deposit, the unseen surcharge or the rug."""
    if result.ret is None:
        return None
    if rugged:
        return result.ret_if_rugged
    extra = (cost_multiplier - ONE) * (result.cost_fee_sol + result.cost_network_sol + result.cost_impact_sol)
    return result.ret - extra / result.size_sol


def _rejected(params: EvalParams, reason: str, flags: frozenset[str] = frozenset()) -> PositionWalk:
    result = assemble_result(
        params, status=PositionStatus.REJECTED, legs=(), reasons=(), entry_slot=None, entry_at=None,
        entry_price_usd=None, exit_at=None, flags=flags, reject_reason=reason,
    )
    return PositionWalk(result, None)


def _check_latency(settings) -> None:
    if not 0 < settings.latency_seconds < MAX_LATENCY_SECONDS:
        raise ValueError(f"latency_seconds must be in (0, {MAX_LATENCY_SECONDS}) for the offline evaluator")


def _decision_rate(series: PositionSeries, pool_address: str, row: ObsRow) -> Decimal | None:
    """Rate of the decision row, falling back to the last valid one of the pool's own series."""
    if row.sol_usd > 0:
        return row.sol_usd
    earlier = list(series.rows_after(pool_address, row.slot - RATE_LOOKBACK_SLOTS, until_slot=row.slot - 1))
    for candidate in reversed(earlier):
        if candidate.sol_usd > 0:
            return candidate.sol_usd
    return None


def walk_position(
    series: PositionSeries, pool_address: str, signal_slot: int, decided_at: datetime, reason: str, params: EvalParams,
) -> PositionWalk:
    settings = params.settings
    _check_latency(settings)
    size, _, _ = _money(settings)
    decision = series.get(pool_address, signal_slot)
    if decision is None:
        return _rejected(params, "no_entry")
    flags: set[str] = set()
    rate = _decision_rate(series, pool_address, decision)
    if rate is None:
        return _rejected(params, "no_sol_price")
    if decision.sol_usd <= 0:
        flags.add("rate_fallback")
    if size * rate > decision.liquidity_usd * usd(settings.max_size_liquidity_fraction):
        return _rejected(params, "size_over_liquidity_cap", frozenset(flags))
    due = decided_at + timedelta(seconds=settings.latency_seconds)
    rows = _rows(series, pool_address, signal_slot, params)
    entry = None
    for row in rows:
        if row.received_at >= due:
            entry = row
            break
    if entry is None:
        return _rejected(params, "no_entry", frozenset(flags))
    grace = timedelta(seconds=2 * max(settings.dense_sample_seconds, settings.sparse_sample_seconds))
    if due + grace < entry.received_at:
        return _rejected(params, "no_snapshot_after_latency", frozenset(flags))
    if entry.sol_usd > 0:
        rate = entry.sol_usd          # only the entry row's own rate; skipped rows never update it (engine parity)
    else:
        flags.add("rate_fallback")
    if entry.price_usd > decision.price_usd * (ONE + usd(settings.entry_max_price_deviation)):
        return _rejected(params, "price_deviation", frozenset(flags))
    quote = quote_buy(snapshot_of(entry), size * rate, params.sim)
    if not quote.accepted:
        return _rejected(params, quote.reason or "rejected", frozenset(flags))
    plan = build_plan(quote.price_usd, entry.received_at, settings)
    state = PlanState(peak_price_usd=entry.price_usd)
    leg = buy_leg(entry, quote, rate, reason, params)
    return _run_exits(rows, params, entry, quote, plan, state, rate, (leg,), frozenset(flags))


def _rows(series: PositionSeries, pool_address: str, slot: int, params: EvalParams) -> Iterator[ObsRow]:
    """Rows after `slot`, cut at the end of the data range."""
    for row in series.rows_after(pool_address, slot):
        if row.received_at >= params.end_at:
            return
        yield row


def evaluate_position(
    series: PositionSeries, pool_address: str, signal_slot: int, decided_at: datetime, reason: str, params: EvalParams,
) -> PositionResult:
    return walk_position(series, pool_address, signal_slot, decided_at, reason, params).result


@dataclass(frozen=True)
class _Order:
    """An exit decided on one row and filled on the first row at or after `due_at` (it never expires)."""

    reason: str
    fraction: Decimal
    level_usd: Decimal | None
    due_at: datetime


def _observe(plan, state: PlanState, row: ObsRow, latency: timedelta) -> _Order | None:
    """Engine `_observe_positions`: update the peak, then ask the plan for an exit."""
    state.observe(row.price_usd)
    decision: PlanExit | None = evaluate_plan(plan, state, row.price_usd, row.received_at)
    if decision is None:
        return None
    return _Order(decision.kind, decision.fraction, decision.level_usd, row.received_at + latency)


def _run_exits(
    rows: Iterator[ObsRow], params: EvalParams, entry: ObsRow, quote: Quote, plan, state: PlanState, rate: Decimal,
    legs: tuple[LegResult, ...], flags: frozenset[str],
) -> PositionWalk:
    """Walk the rows after the fill in the engine's `process()` order: fill a due sell, then observe the position."""
    latency = timedelta(seconds=params.settings.latency_seconds)
    fee_rate = params.sim.dex_fee_rate
    leg_list, reasons, flag_set = list(legs), [], set(flags)
    remaining, last, pending = quote.quantity, entry, None

    def finished(row: ObsRow, *, deposit_lost: bool = False) -> PositionWalk:
        result = assemble_result(
            params, status=PositionStatus.CLOSED, legs=tuple(leg_list), reasons=tuple(reasons), entry_slot=entry.slot,
            entry_at=entry.received_at, entry_price_usd=quote.price_usd, exit_at=row.received_at,
            flags=frozenset(flag_set), deposit_lost=deposit_lost,
        )
        return PositionWalk(result, None)

    def still_open(next_row: ObsRow | None, why: str) -> PositionWalk:
        result = assemble_result(
            params, status=PositionStatus.OPEN_AT_END, legs=tuple(leg_list), reasons=tuple(reasons),
            entry_slot=entry.slot, entry_at=entry.received_at, entry_price_usd=quote.price_usd, exit_at=None,
            flags=frozenset(flag_set | {why}),
        )
        tail = OpenTail(
            last, next_row, remaining, entry.liquidity_usd, rate, pending.reason if pending else None,
            state.partial_done,
        )
        return PositionWalk(result, tail)

    # the fill happened in step 3 of the entry snapshot, so step 5 observes the new position on that same row
    pending = _observe(plan, state, entry, latency)
    for row in rows:
        if row.slot - last.slot >= params.unseen.gap_slots:
            return still_open(row, "unseen_gap")
        last = row
        if row.sol_usd > 0:
            rate = row.sol_usd
        if pending is not None and row.received_at >= pending.due_at:
            order, pending = pending, None
            if row.sol_usd <= 0:
                flag_set.add("rate_fallback")
            if params.rug_mode == "pool" and is_unsellable(NETWORK, row.pool_address, params.sim):
                reasons.append("unsellable")
                flag_set.add("rug_pool")
                return finished(row, deposit_lost=True)
            quantity = remaining * order.fraction
            sale = quote_sell(snapshot_of(row), quantity, params.sim)
            proceeds = sale.usd_amount
            if order.level_usd is not None:
                if row.price_usd < order.level_usd:
                    flag_set.add("stop_gap")
                capped = quantity * order.level_usd * (ONE - fee_rate)
                if capped < proceeds:
                    flag_set.add("capped_stop")
                    proceeds = capped
            leg_list.append(sell_leg(row, quantity, sale, proceeds, rate, order.reason, params))
            reasons.append(order.reason)
            remaining -= quantity
            if order.fraction == ONE:
                return finished(row)
            state.partial_done = True
            flag_set.add("partial")
        if pending is None:
            pending = _observe(plan, state, row, latency)
    return still_open(None, "end_of_range")
