"""Discard rules and prior verdict of the evaluation (council 2026-10-12, section 6; preregistration v2, sections 11-12).

Contract: every rule is a pure function of lists of `PairDiff` already built at the right rug rate and cost multiplier
(`base` = 2 % rug, normal costs; `stress` = 5 % rug; `costly` = 2 % rug, costs x1.5); nothing is re-simulated. Rules:
ic (lower limit of the day-bootstrap interval not above 0), cost (mean net return of the signal under x1.5 costs not
above 0), best_5pct (same after dropping the best 5 % of entries, rounded up), concentration (no token and no UTC day
over 25 % of the positive differences), rug (mean net return above 0 at 2 % and at 5 %), halves (equal halves by the
median signal slot, an estimate above 0 in each), sample (amount of data and no token over 10 %), bias (exclusion
rates of the arms more than 10 points apart).

Verdict per strategy, first match wins: `insufficient` (too little data: entries, weeks, days or tokens), `inconclusive`
(MDE above 3 points or missing), `no_go` (any discard), `go`. Overall: `go` if any strategy is `go` (and only for it), else
`insufficient` if any is, else `inconclusive` if any is, else `no_go`. Decimal precision 50, no clock, no I/O.
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, Decimal

from .stats import (
    CTX,
    ExclusionStats,
    PairDiff,
    _total,
    bootstrap_ratio_ci,
    is_inconclusive,
)

DECISIVE_RATE = Decimal("0.02")                 # operator_rug_rate: the rate that decides
STRESS_RATE = Decimal("0.05")                   # also decides (discard)
INFORMATIVE_RATE = Decimal("0.005")             # published, never decides
COST_MULTIPLIER = Decimal("1.5")
BEST_FRACTION = Decimal("0.05")
CONCENTRATION_LIMIT = Decimal("0.25")
MIN_ENTRIES = 500
MIN_SPAN_DAYS = 28                              # four weeks, first to last day inclusive
MIN_DAYS_WITH_ENTRIES = 25
MIN_TOKENS = 30
MAX_TOKEN_SHARE = Decimal("0.10")
T_LEVEL = Decimal("0.9875")                     # Bonferroni 1.25-98.75 as a two-sided t interval
DISCARD_NAMES = ("ic", "cost", "best_5pct", "concentration", "rug", "halves", "sample", "bias")
ZERO = Decimal(0)


@dataclass(frozen=True)
class DiscardResult:
    name: str
    triggered: bool
    detail: tuple[tuple[str, str], ...]          # ordered (key, text) pairs: Decimal as text, flags as true/false


def _result(name: str, triggered: bool, **detail: object) -> DiscardResult:
    return DiscardResult(name, triggered, tuple((k, _text(v)) for k, v in detail.items()))


def _text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return "none" if value is None else str(value)


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    return None if not values else CTX.divide(_total(values), Decimal(len(values)))


def _slot(diff: PairDiff) -> int:
    """The signal slot: ids are derived from content as '<strategy>|<mint>|<slot>'."""
    return int(diff.signal_id.rsplit("|", 1)[1])


def ic_discard(ci: tuple[Decimal, Decimal, Decimal] | None) -> DiscardResult:
    """The interval must exclude zero from below; a wholly negative one cannot be a go either."""
    if ci is None:
        return _result("ic", True)
    estimate, lower, upper = ci
    return _result("ic", lower <= 0, estimate=estimate, lower=lower, upper=upper)


def cost_discard(costly: Sequence[PairDiff]) -> DiscardResult:
    mean = _mean([d.ret_signal for d in costly])
    return _result("cost", mean is None or mean <= 0, mean=mean, n=len(costly))


def best_five_discard(base: Sequence[PairDiff]) -> DiscardResult:
    ordered = sorted(base, key=lambda d: (-d.ret_signal, d.signal_id))
    removed = int((Decimal(len(ordered)) * BEST_FRACTION).to_integral_value(ROUND_CEILING))
    mean = _mean([d.ret_signal for d in ordered[removed:]])
    return _result("best_5pct", mean is None or mean <= 0, removed=removed, n=len(ordered) - removed, mean=mean)


def _max_share(positive: Mapping[object, Decimal], total: Decimal) -> Decimal:
    return max((CTX.divide(v, total) for v in positive.values()), default=ZERO)


def concentration_discard(base: Sequence[PairDiff]) -> DiscardResult:
    by_token: dict[str, Decimal] = {}
    by_day: dict[date, Decimal] = {}
    for d in base:
        if d.diff > 0:
            by_token[d.mint] = CTX.add(by_token.get(d.mint, ZERO), d.diff)
            by_day[d.day] = CTX.add(by_day.get(d.day, ZERO), d.diff)
    total = _total(list(by_token.values()))
    token_share = _max_share(by_token, total) if total > 0 else ZERO
    day_share = _max_share(by_day, total) if total > 0 else ZERO
    return _result("concentration", max(token_share, day_share) > CONCENTRATION_LIMIT,
                   max_token_share=token_share, max_day_share=day_share)


def rug_discard(base: Sequence[PairDiff], stress: Sequence[PairDiff]) -> DiscardResult:
    at_2, at_5 = _mean([d.ret_signal for d in base]), _mean([d.ret_signal for d in stress])
    triggered = at_2 is None or at_5 is None or at_2 <= 0 or at_5 <= 0
    return _result("rug", triggered, mean_at_2pct=at_2, mean_at_5pct=at_5)


def halves_discard(base: Sequence[PairDiff]) -> DiscardResult:
    """Split by position in the (slot, id) order into two halves of the same size; with an odd count the median entry
    stays out. Each half needs an estimate (sum of differences / entries) above 0."""
    ordered = sorted(base, key=lambda d: (_slot(d), d.signal_id))
    per_half = len(ordered) // 2
    if per_half == 0:
        return _result("halves", True, first=None, second=None, per_half=0)
    first = _mean([d.diff for d in ordered[:per_half]])
    second = _mean([d.diff for d in ordered[len(ordered) - per_half:]])
    return _result("halves", first <= 0 or second <= 0, first=first, second=second, per_half=per_half)


def _sample_checks(base: Sequence[PairDiff]) -> dict[str, tuple[object, bool]]:
    days = {d.day for d in base}
    tokens: dict[str, int] = {}
    for d in base:
        tokens[d.mint] = tokens.get(d.mint, 0) + 1
    span = (max(days) - min(days)).days + 1 if days else 0
    share = CTX.divide(Decimal(max(tokens.values())), Decimal(len(base))) if base else ZERO
    return {
        "entries": (len(base), len(base) >= MIN_ENTRIES),
        "days_with_entries": (len(days), len(days) >= MIN_DAYS_WITH_ENTRIES),
        "span_days": (span, span >= MIN_SPAN_DAYS),
        "tokens": (len(tokens), len(tokens) >= MIN_TOKENS),
        "max_token_share": (share, share <= MAX_TOKEN_SHARE),
    }


def sample_discard(base: Sequence[PairDiff]) -> DiscardResult:
    checks = _sample_checks(base)
    detail: dict[str, object] = {}
    for key, (value, ok) in checks.items():
        detail[key] = value
        detail["span_ok" if key == "span_days" else f"{key}_ok"] = ok
    return _result("sample", not all(ok for _, ok in checks.values()), **detail)


def _amount_is_short(base: Sequence[PairDiff]) -> bool:
    """Too little data (not a concentration problem): the amount criteria of the sample rule."""
    checks = _sample_checks(base)
    return not all(checks[key][1] for key in ("entries", "days_with_entries", "span_days", "tokens"))


def bias_discard(exclusion: ExclusionStats) -> DiscardResult:
    return _result("bias", exclusion.biased, signal_rate=exclusion.signal_rate, shadow_rate=exclusion.shadow_rate,
                   gap=exclusion.gap)


def day_stats(diffs: Sequence[PairDiff]) -> tuple[int, Decimal]:
    """(days with entries, share of the entries on the busiest day)."""
    per_day: dict[date, int] = {}
    for d in diffs:
        per_day[d.day] = per_day.get(d.day, 0) + 1
    if not per_day:
        return 0, ZERO
    return len(per_day), CTX.divide(Decimal(max(per_day.values())), Decimal(len(diffs)))


def t_quantile(p: Decimal, df: int) -> Decimal:
    """Student t quantile by the Cornish-Fisher series (Abramowitz-Stegun 26.7.5): about 1e-3 for df >= 10. Informative
    control only; the decision uses the percentile bootstrap. Rounded to 9 places so the text is stable."""
    x = statistics.NormalDist().inv_cdf(float(p))
    v = float(df)
    value = (x + (x**3 + x) / (4 * v) + (5 * x**5 + 16 * x**3 + 3 * x) / (96 * v**2)
             + (3 * x**7 + 19 * x**5 + 17 * x**3 - 15 * x) / (384 * v**3)
             + (79 * x**9 + 776 * x**7 + 1482 * x**5 - 1920 * x**3 - 945 * x) / (92160 * v**4))
    return Decimal(value).quantize(Decimal("1e-9"))


def t_interval_by_days(diffs: Sequence[PairDiff]) -> tuple[Decimal, Decimal, Decimal] | None:
    """Control interval: ratio estimate sum(diff)/n over UTC-day blocks, linearised standard error, t margin with
    (days - 1) degrees of freedom. None with fewer than two days."""
    sums: dict[date, Decimal] = {}
    counts: dict[date, int] = {}
    for d in diffs:
        sums[d.day] = CTX.add(sums.get(d.day, ZERO), d.diff)
        counts[d.day] = counts.get(d.day, 0) + 1
    if len(sums) < 2:
        return None
    n = Decimal(sum(counts.values()))
    ratio = CTX.divide(_total(list(sums.values())), n)
    squares = [CTX.power(CTX.subtract(sums[day], CTX.multiply(ratio, Decimal(counts[day]))), 2) for day in sorted(sums)]
    blocks = Decimal(len(sums))
    variance = CTX.divide(CTX.multiply(blocks, _total(squares)), CTX.multiply(blocks - 1, CTX.power(n, 2)))
    margin = CTX.multiply(t_quantile(T_LEVEL, len(sums) - 1), CTX.sqrt(variance))
    return ratio, CTX.subtract(ratio, margin), CTX.add(ratio, margin)


@dataclass(frozen=True)
class Assessment:
    strategy: str
    n_entries: int
    n_days: int
    max_day_share: Decimal
    mean_signal_net: Decimal | None              # base: 2 % rug, normal costs
    mean_signal_net_cost15: Decimal | None
    ci: tuple[Decimal, Decimal, Decimal] | None  # percentile day-bootstrap, 1.25-98.75
    t_interval: tuple[Decimal, Decimal, Decimal] | None
    discards: tuple[DiscardResult, ...]
    insufficient: bool


def assess_strategy(
    strategy: str, *, base: Sequence[PairDiff], stress: Sequence[PairDiff], costly: Sequence[PairDiff],
    exclusion: ExclusionStats, seed: int, bootstrap: int = 10000,
) -> Assessment:
    ci = bootstrap_ratio_ci(base, seed=seed, strategy=strategy, resamples=bootstrap) if base else None
    n_days, max_share = day_stats(base)
    discards = (
        ic_discard(ci), cost_discard(costly), best_five_discard(base), concentration_discard(base),
        rug_discard(base, stress), halves_discard(base), sample_discard(base), bias_discard(exclusion),
    )
    return Assessment(
        strategy, len(base), n_days, max_share, _mean([d.ret_signal for d in base]),
        _mean([d.ret_signal for d in costly]), ci, t_interval_by_days(base), discards, _amount_is_short(base),
    )


def verdict_for(assessment: Assessment, mde: Decimal | None) -> str:
    if assessment.insufficient:
        return "insufficient"
    if mde is None or is_inconclusive(mde):        # no MDE: the power cannot be established, never a go
        return "inconclusive"
    return "no_go" if any(d.triggered for d in assessment.discards) else "go"


def overall_verdict(verdicts: Mapping[str, str]) -> tuple[str, tuple[str, ...]]:
    """(verdict, strategies it is a go for)."""
    wins = tuple(sorted(name for name, verdict in verdicts.items() if verdict == "go"))
    if wins:
        return "go", wins
    for verdict in ("insufficient", "inconclusive"):
        if verdict in verdicts.values():
            return verdict, ()
    return ("no_go", ()) if verdicts else ("insufficient", ())
