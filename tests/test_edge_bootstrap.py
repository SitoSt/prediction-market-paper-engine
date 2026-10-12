import random
import time
from datetime import date, timedelta
from decimal import Decimal

import pytest

from prediction_engine.memecoin.edge.stats import PairDiff, bootstrap_ratio_ci

D0 = date(2026, 11, 1)


def diff(day_offset: int, value: str, n: int = 0) -> PairDiff:
    """One synthetic pair; `n` only makes the signal id unique."""
    v = Decimal(value)
    return PairDiff(
        signal_id=f"breakout|m{n}|{day_offset}", strategy="breakout", day=D0 + timedelta(days=day_offset),
        mint=f"m{n}", ret_signal=v, ret_shadow_mean=Decimal(0), diff=v, n_valid_shadows=20,
        components={"fee": Decimal(0), "red": Decimal(0), "impact": Decimal(0)},
    )


def many(days: int, per_day: int, rng: random.Random) -> list[PairDiff]:
    return [diff(d, str(round(rng.uniform(-0.2, 0.3), 4)), d * 100 + k) for d in range(days) for k in range(per_day)]


def test_constant_differences_give_a_degenerate_interval_at_the_constant():
    diffs = [diff(d, "0.01", d * 10 + k) for d in range(10) for k in range(3 if d % 2 else 1)]
    est, lo, hi = bootstrap_ratio_ci(diffs, seed=1, strategy="breakout", resamples=500)
    assert est == lo == hi == Decimal("0.01")


def test_ratio_is_weighted_by_entries_not_by_days():
    # day 0: 1 entry of 1.0; day 1: 3 entries of 0.0 -> estimate 1/4, not the mean of day means (0.5)
    diffs = [diff(0, "1", 0), diff(1, "0", 1), diff(1, "0", 2), diff(1, "0", 3)]
    est, lo, hi = bootstrap_ratio_ci(diffs, seed=3, strategy="breakout", resamples=2000)
    assert est == Decimal("0.25")
    assert lo == Decimal(0) and hi == Decimal(1)        # resamples: (d0,d0)=1, (d1,d1)=0, mixed=1/4


def test_two_day_resample_percentiles_are_the_extremes():
    diffs = [diff(0, "1", 0), diff(1, "-1", 1)]
    est, lo, hi = bootstrap_ratio_ci(diffs, seed=5, strategy="breakout", resamples=1000)
    assert est == Decimal(0) and lo == Decimal(-1) and hi == Decimal(1)


def test_deterministic_and_changes_with_seed_and_strategy():
    diffs = many(12, 4, random.Random(0))
    a = bootstrap_ratio_ci(diffs, seed=9, strategy="breakout", resamples=300)
    assert a == bootstrap_ratio_ci(diffs, seed=9, strategy="breakout", resamples=300)
    assert a[0] == bootstrap_ratio_ci(diffs, seed=10, strategy="breakout", resamples=300)[0]
    assert a[1:] != bootstrap_ratio_ci(diffs, seed=10, strategy="breakout", resamples=300)[1:]
    assert a[1:] != bootstrap_ratio_ci(diffs, seed=9, strategy="dip", resamples=300)[1:]


def test_invariant_to_input_order():
    diffs = many(12, 4, random.Random(1))
    shuffled = diffs[:]
    random.Random(2).shuffle(shuffled)
    assert bootstrap_ratio_ci(diffs, seed=4, strategy="s", resamples=300) == bootstrap_ratio_ci(
        shuffled, seed=4, strategy="s", resamples=300
    )


def test_interval_brackets_the_estimate_and_uses_decimals():
    diffs = many(20, 5, random.Random(3))
    est, lo, hi = bootstrap_ratio_ci(diffs, seed=4, strategy="s", resamples=1000)
    assert all(isinstance(x, Decimal) for x in (est, lo, hi))
    assert lo <= est <= hi


def test_empty_input_and_bad_resamples_are_rejected():
    with pytest.raises(ValueError):
        bootstrap_ratio_ci([], seed=1, strategy="s")
    with pytest.raises(ValueError):
        bootstrap_ratio_ci([diff(0, "1")], seed=1, strategy="s", resamples=0)


def test_single_day_collapses_to_the_estimate():
    est, lo, hi = bootstrap_ratio_ci([diff(0, "0.1", 0), diff(0, "0.3", 1)], seed=1, strategy="s", resamples=50)
    assert est == lo == hi == Decimal("0.2")


def test_ten_thousand_resamples_with_500_pairs_run_fast():
    diffs = many(28, 18, random.Random(4))                     # 504 pairs, 28 UTC days
    start = time.perf_counter()
    est, lo, hi = bootstrap_ratio_ci(diffs, seed=20261012, strategy="breakout")      # default: 10 000
    elapsed = time.perf_counter() - start
    assert lo <= est <= hi
    assert elapsed < 10, elapsed
