"""Builders for the pair, discard and report tests (plan D): results and entries written by hand, no evaluation."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from memecoin_helpers import NOW
from slot_helpers import BASE

from prediction_engine.memecoin.edge.collect import SignalEntry
from prediction_engine.memecoin.edge.shadows import ShadowPick
from prediction_engine.memecoin.edge.stats import (
    PairDiff,
    PairInput,
    ShadowResult,
)
from prediction_engine.memecoin.edge.types import PositionResult, PositionStatus
from prediction_engine.memecoin.operator_storage import to_json
from prediction_engine.memecoin.slots import slot_start
from prediction_engine.memecoin.strategies_v2 import SignalRecord

D = Decimal
SIZE = D("0.025")
RUG_RATES = (D("0.005"), D("0.02"), D("0.05"))
END = NOW + timedelta(days=60)                  # far enough that nothing is censored unless a test asks for it


def at_hours(hours: float) -> datetime:
    return NOW + timedelta(hours=hours)


def closed(ret, *, entry_at=None, exit_at=None, fee="0.0001", red="0.0004", impact="0.0002", flags=()):
    """A CLOSED result with the given return; `cost_*` are the leg totals (SOL) used by the x1.5 cost."""
    entry_at = entry_at or at_hours(1)
    return PositionResult(
        status=PositionStatus.CLOSED, reject_reason=None, reasons=("cap",), entry_slot=BASE + 1, entry_at=entry_at,
        entry_price_usd=D(1), exit_at=exit_at or entry_at + timedelta(hours=2), size_sol=SIZE, pnl_sol=D(ret) * SIZE,
        ret=D(ret), ret_if_rugged=D("-1.0596"), cost_fee_sol=D(fee), cost_network_sol=D(red), cost_impact_sol=D(impact),
        flags=frozenset(flags), legs=(),
    )


def rejected(reason="price_deviation"):
    return PositionResult(
        status=PositionStatus.REJECTED, reject_reason=reason, reasons=(), entry_slot=None, entry_at=None,
        entry_price_usd=None, exit_at=None, size_sol=SIZE, pnl_sol=None, ret=None, ret_if_rugged=D("-1.0596"),
        cost_fee_sol=D(0), cost_network_sol=D(0), cost_impact_sol=D(0), flags=frozenset(), legs=(),
    )


def record(mint="mintY", *, strategy="breakout_24h", slot=BASE + 300, liquidity="100000", h24="5") -> SignalRecord:
    return SignalRecord(
        signal_id=f"{strategy}|{mint}|{slot}", strategy=strategy, strategy_version="1", reason=strategy, mint=mint,
        pool_address=f"pool-{mint}", pool_changed=False, slot=slot, decided_at=slot_start(slot) + timedelta(seconds=1),
        price_usd=D("1.03"), price_sol=None, max_24h_usd=D(1), return_12=None, liquidity_usd=D(liquidity),
        liquidity_12_ago_usd=None, h1_change_pct=None, h24_change_pct=None if h24 is None else D(h24), observed_slots=300, max_gap_slots=0,
        anchored=True, warm=True, universe_size=0)


def entry(rec: SignalRecord, *, shadows=20, status="ok") -> SignalEntry:
    picks = tuple(ShadowPick(f"mintS{i}", f"pool-S{i}", i, f"{i:064x}") for i in range(shadows))
    return SignalEntry(rec, to_json(rec), slot_start(rec.slot).date(), status, picks if status == "ok" else (), shadows)


def shadow(pick: ShadowPick, result: PositionResult, *, rugged=()) -> ShadowResult:
    """A shadow result; `rugged` lists the rates at which its draw rugs."""
    return ShadowResult(pick, result, {rate: rate in rugged for rate in RUG_RATES})


def pair_input(mint="mintY", *, strategy="breakout_24h", slot=BASE + 300, signal=None, shadow_rets=None, shadows=20,
               status="ok", signal_rugged=(), **record_fields):
    """A `PairInput`: the signal's result (default +10 %) and `shadows` shadow results (default +2 % each).
    `shadow_rets` is a list with one entry per shadow: a return, or a result (e.g. `rejected()`)."""
    rec = record(mint, strategy=strategy, slot=slot, **record_fields)
    item = entry(rec, shadows=shadows, status=status)
    sig = signal if signal is not None else closed("0.10")
    rets = shadow_rets if shadow_rets is not None else ["0.02"] * len(item.shadows)
    results = tuple(
        shadow(pick, r if isinstance(r, PositionResult) else closed(r)) for pick, r in zip(item.shadows, rets, strict=True)
    )
    return PairInput(item, sig, {rate: rate in signal_rugged for rate in RUG_RATES}, results)


def pair_diff(i, *, day=0, mint=None, diff="0.05", ret="0.05", strategy="breakout_24h", slot=None):
    """A `PairDiff` written by hand: entry number `i` on UTC day `day` (counted from 2026-10-01)."""
    mint = mint or f"mint{i}"
    slot = BASE + i if slot is None else slot
    return PairDiff(
        signal_id=f"{strategy}|{mint}|{slot}", strategy=strategy, day=date(2026, 10, 1) + timedelta(days=day), mint=mint,
        ret_signal=D(ret), ret_shadow_mean=D(ret) - D(diff), diff=D(diff), n_valid_shadows=20,
        components={"fee": D("0.0001"), "red": D("0.0004"), "impact": D("0.0002")})
