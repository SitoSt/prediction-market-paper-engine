"""Builders for the pair, discard and report tests (plan D): results and entries written by hand, no evaluation."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from memecoin_helpers import NOW
from slot_helpers import BASE

from prediction_engine.memecoin.edge.collect import SignalEntry
from prediction_engine.memecoin.edge.coverage import DayCoverage
from prediction_engine.memecoin.edge.reconcile import Reconciliation
from prediction_engine.memecoin.edge.run import EvalOptions, Evaluation
from prediction_engine.memecoin.edge.shadows import ShadowPick
from prediction_engine.memecoin.edge.stats import (
    PairDiff,
    PairInput,
    ShadowResult,
    classify_pairs,
)
from prediction_engine.memecoin.edge.types import PositionResult, PositionStatus
from prediction_engine.memecoin.operator_storage import to_json
from prediction_engine.memecoin.slots import slot_start
from prediction_engine.memecoin.strategies_v2 import SignalRecord

D = Decimal
SIZE = D("0.025")
LOSS = D("-1.0596")                            # -(size + network fee + deposit) / size
END = NOW + timedelta(days=60)                  # far enough that nothing is censored unless a test asks for it


def at_hours(hours: float) -> datetime:
    return NOW + timedelta(hours=hours)


def closed(ret, *, entry_at=None, exit_at=None, fee="0.0001", red="0.0004", impact="0.0002", flags=()):
    """A CLOSED result with the given return; `cost_*` are the leg totals (SOL) used by the x1.5 cost."""
    entry_at = entry_at or at_hours(1)
    return PositionResult(
        status=PositionStatus.CLOSED, reject_reason=None, reasons=("cap",), entry_slot=BASE + 1, entry_at=entry_at,
        entry_price_usd=D(1), exit_at=exit_at or entry_at + timedelta(hours=2), size_sol=SIZE, pnl_sol=D(ret) * SIZE,
        ret=D(ret), ret_if_rugged=LOSS, cost_fee_sol=D(fee), cost_network_sol=D(red), cost_impact_sol=D(impact),
        flags=frozenset(flags), legs=(),
    )


def rejected(reason="price_deviation"):
    return PositionResult(
        status=PositionStatus.REJECTED, reject_reason=reason, reasons=(), entry_slot=None, entry_at=None,
        entry_price_usd=None, exit_at=None, size_sol=SIZE, pnl_sol=None, ret=None, ret_if_rugged=LOSS,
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


def with_risk(ret, rate="0.02"):
    """The return of an entry once the assumed total-loss risk is composed as an expected value."""
    return (1 - D(rate)) * D(ret) + D(rate) * LOSS


def pair_input(mint="mintY", *, strategy="breakout_24h", slot=BASE + 300, signal=None, shadow_rets=None, shadows=20,
               status="ok", **record_fields):
    """A `PairInput`: the signal's result (default +10 %) and `shadows` shadow results (default +2 % each).
    `shadow_rets` is a list with one entry per shadow: a return, or a result (e.g. `rejected()`)."""
    rec = record(mint, strategy=strategy, slot=slot, **record_fields)
    item = entry(rec, shadows=shadows, status=status)
    sig = signal if signal is not None else closed("0.10")
    rets = shadow_rets if shadow_rets is not None else ["0.02"] * len(item.shadows)
    results = tuple(
        ShadowResult(pick, r if isinstance(r, PositionResult) else closed(r)) for pick, r in zip(item.shadows, rets, strict=True)
    )
    return PairInput(item, sig, results)


def pair_diff(i, *, day=0, mint=None, diff="0.05", ret="0.05", strategy="breakout_24h", slot=None):
    """A `PairDiff` written by hand: entry number `i` on UTC day `day` (counted from 2026-10-01)."""
    mint = mint or f"mint{i}"
    slot = BASE + i if slot is None else slot
    return PairDiff(
        signal_id=f"{strategy}|{mint}|{slot}", strategy=strategy, day=date(2026, 10, 1) + timedelta(days=day), mint=mint,
        ret_signal=D(ret), ret_shadow_mean=D(ret) - D(diff), diff=D(diff), n_valid_shadows=20,
        components={"fee": D("0.0001"), "red": D("0.0004"), "impact": D("0.0002")})


# ------------------------------------------------------------------------------------- whole evaluations by hand

def bulk_inputs(n, *, strategy="breakout_24h", days=45, signal_ret="0.08", rejected_every=0, first_day=0):
    """`n` pairs of one strategy on `days` UTC days (different coins, so nothing is locked). Shadows return 2-4 %
    (varying per signal), so the difference is positive whenever the signal returns `signal_ret`. Every
    `rejected_every`-th signal is rejected when that is not 0."""
    inputs = []
    for i in range(n):
        slot = BASE + 288 * (first_day + i % days) + 6 + i // days
        decided = slot_start(slot) + timedelta(seconds=1)
        signal = rejected() if rejected_every and i % rejected_every == 0 else closed(
            signal_ret, entry_at=decided + timedelta(seconds=305), exit_at=decided + timedelta(hours=3))
        shadow_ret = str(D("0.02") + D(i % 3) / 100)
        inputs.append(pair_input(f"{strategy[:3]}{i}", strategy=strategy, slot=slot, signal=signal,
                                 shadow_rets=[shadow_ret] * 20))
    return inputs


EXACT = Reconciliation(run_id="run", exact=True, n_run=1200, n_evaluator=1200, n_matched=1200, only_in_run=(),
                       only_in_evaluator=(), json_differs=(), outcomes=(), warnings=())


def evaluation_of(inputs, *, bootstrap=50, seed=7, low_days=(), reconciliation=EXACT, end=END, last_row_at=None):
    """An `Evaluation` assembled from hand-made `PairInput`s: all three unseen policies give the same inputs.
    `low_days` are dates whose coverage is 50 % instead of 100 %."""
    options = EvalOptions(start=NOW, end=end, seed=seed, bootstrap=bootstrap, run_id="run", code_commit="c" * 40)
    days = sorted({item.entry.day for item in inputs})
    coverage = {day: DayCoverage(day, 100, 50 if day in low_days else 100, 5) for day in days}
    policies = {name: tuple(inputs) for name in ("surcharge_0", "surcharge_30", "total_loss")}
    return Evaluation(
        options=options, settings_fingerprint="f" * 16, strategy_versions=(("breakout_24h", "1"), ("dip_reversion", "1")),
        source_sha256="a" * 64, series_sha256="b" * 64, first_snapshot_id=1, last_snapshot_id=99, series_rows=10,
        late_rows=0, cache_hit=False, entries=tuple(item.entry for item in inputs), inputs=tuple(inputs),
        inputs_by_policy=policies, pairs=tuple(classify_pairs(inputs, end_at=end)), coverage=coverage,
        reconciliation=reconciliation, last_row_at=last_row_at or end)
