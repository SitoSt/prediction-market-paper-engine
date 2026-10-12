"""Day-block bootstrap and minimum detectable effect of the offline evaluation (plan D).

Contract: the block is the UTC day of the signal slot; the statistic is `sum(diff) / n_entries` over the resampled
days (weighted by entries). Days are picked with sha256, never with a PRNG, so the result is bit-for-bit
reproducible and independent of input order. Decimal precision 50, ROUND_HALF_EVEN. No clock, no I/O.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal

CTX = Context(prec=50, rounding=ROUND_HALF_EVEN)
BOOTSTRAP_TAG = "bootstrap-v2"
MDE_PICK_TAG = "mde-v2"
MDE_LABEL = "mde"                                  # plays the role of the strategy in the resampling hash
INCONCLUSIVE_MDE = Decimal("0.03")
CENSOR_WINDOW = timedelta(hours=48)               # an entry needs 48 h of data after it (council section 5)


@dataclass(frozen=True)
class PairDiff:
    signal_id: str
    strategy: str
    day: date
    mint: str
    ret_signal: Decimal                          # return in SOL = pnl_sol / size_sol (rug composed at the requested rate)
    ret_shadow_mean: Decimal                     # mean of the valid shadows (never replaced)
    diff: Decimal                                # ret_signal - ret_shadow_mean
    n_valid_shadows: int
    components: Mapping[str, Decimal]            # {"fee", "red", "impact"} of the signal in SOL (x1.5 cost without resimulating)


def _resampled_ratios(
    day_sums: Sequence[Decimal], day_counts: Sequence[int], *, seed: int, label: str, resamples: int
) -> list[Decimal]:
    """`resamples` ratios sum/n over days drawn with replacement; day i of resample b = sha256(seed|tag|label|b|i)."""
    n_days = len(day_sums)
    ratios: list[Decimal] = []
    prefix = f"{seed}|{BOOTSTRAP_TAG}|{label}|"
    for b in range(resamples):
        total = Decimal(0)
        count = 0
        for i in range(n_days):
            digest = hashlib.sha256(f"{prefix}{b}|{i}".encode()).digest()
            j = int.from_bytes(digest[:8], "big") % n_days
            total = CTX.add(total, day_sums[j])
            count += day_counts[j]
        ratios.append(CTX.divide(total, Decimal(count)))
    return ratios


def _percentile(sorted_values: Sequence[Decimal], pct: Decimal) -> Decimal:
    """Linear interpolation between order statistics at position pct/100 * (n - 1)."""
    position = CTX.divide(CTX.multiply(pct, Decimal(len(sorted_values) - 1)), Decimal(100))
    low = int(position)                                      # position >= 0, so this is the floor
    if low >= len(sorted_values) - 1:
        return sorted_values[-1]
    frac = CTX.subtract(position, Decimal(low))
    return CTX.add(sorted_values[low], CTX.multiply(CTX.subtract(sorted_values[low + 1], sorted_values[low]), frac))


def bootstrap_ratio_ci(
    diffs: Sequence[PairDiff], *, seed: int, strategy: str, resamples: int = 10000,
    low_pct: Decimal = Decimal("1.25"), high_pct: Decimal = Decimal("98.75"),
) -> tuple[Decimal, Decimal, Decimal]:
    """(estimate, lower, upper): estimate = sum(diff)/n; percentile interval (Bonferroni 1.25-98.75 by default)."""
    if not diffs:
        raise ValueError("bootstrap_ratio_ci needs at least one pair")
    if resamples < 1:
        raise ValueError("resamples must be >= 1")
    sums: dict[date, Decimal] = {}
    counts: dict[date, int] = {}
    for pair in diffs:
        sums[pair.day] = CTX.add(sums.get(pair.day, Decimal(0)), pair.diff)
        counts[pair.day] = counts.get(pair.day, 0) + 1
    days = sorted(sums)                                      # canonical order: independent of the input order
    day_sums = [sums[d] for d in days]
    day_counts = [counts[d] for d in days]
    estimate = CTX.divide(_total(day_sums), Decimal(sum(day_counts)))
    ratios = sorted(_resampled_ratios(day_sums, day_counts, seed=seed, label=strategy, resamples=resamples))
    return estimate, _percentile(ratios, low_pct), _percentile(ratios, high_pct)


def _total(values: Sequence[Decimal]) -> Decimal:
    total = Decimal(0)
    for v in values:
        total = CTX.add(total, v)
    return total


def mde_from_shadows(
    shadow_returns: Mapping[str, Sequence[Sequence[Decimal]]], *, seed: int, bootstrap: int = 10000,
    power_factor: Decimal = Decimal("3.1"),
) -> Decimal:
    """MDE ~ power_factor * SE of the day-bootstrapped mean pseudo-difference (council section 7).

    Takes ONLY shadow returns (ISO day -> per signal, the returns of its shadows): the signal's own returns cannot
    be passed by design. Pseudo-difference of a signal = one shadow minus the mean of the others; the shadow is
    picked by hash from the signal's canonical position, so the input order does not matter. Signals with fewer
    than two shadows are skipped.
    """
    day_sums: list[Decimal] = []
    day_counts: list[int] = []
    for day in sorted(shadow_returns):
        signals = sorted(tuple(sorted(s)) for s in shadow_returns[day] if len(s) >= 2)
        total = Decimal(0)
        for position, rets in enumerate(signals):
            digest = hashlib.sha256(f"{seed}|{MDE_PICK_TAG}|{day}|{position}".encode()).digest()
            picked = int.from_bytes(digest[:8], "big") % len(rets)
            others = _total(rets[:picked] + rets[picked + 1:])
            total = CTX.add(total, CTX.subtract(rets[picked], CTX.divide(others, Decimal(len(rets) - 1))))
        if signals:
            day_sums.append(total)
            day_counts.append(len(signals))
    if not day_sums:
        raise ValueError("mde_from_shadows needs at least one signal with two or more shadows")
    ratios = _resampled_ratios(day_sums, day_counts, seed=seed, label=MDE_LABEL, resamples=bootstrap)
    if len(ratios) < 2:
        raise ValueError("bootstrap must be >= 2 to estimate a standard error")
    mean = CTX.divide(_total(ratios), Decimal(len(ratios)))
    var = CTX.divide(_total([CTX.power(CTX.subtract(r, mean), 2) for r in ratios]), Decimal(len(ratios) - 1))
    return CTX.multiply(power_factor, CTX.sqrt(var))


def is_inconclusive(mde: Decimal, limit: Decimal = INCONCLUSIVE_MDE) -> bool:
    """True when the MDE exceeds `limit` (3 percentage points per trade): the prior verdict is 'not conclusive'."""
    return mde > limit


def is_censored(entry_at: datetime, end_at: datetime) -> bool:
    """Right censoring: only entries with `entry_at <= end_at - 48 h` count, the same in both arms."""
    return entry_at > end_at - CENSOR_WINDOW
