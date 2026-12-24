"""Go/no-go rules and verdict of the evaluation (preregistration v2, sections 8, 11 and 12).

Contract: every rule is a pure function of lists of `PairDiff` already built with the assumed total-loss risk composed as
an expected value (`base` = 2 %, normal costs; `costly` = 2 %, costs x1.5; `unseen_lost` = 2 %, every unseen position a
total loss); nothing is re-simulated. A strategy is a go only when ALL of these pass:
edge (one-sided t lower limit by UTC days of the paired difference above 0), net (the same limit of the signal's net
return above 0), halves (mean net return above 0 in each half of the period), top_token (mean net return above 0 without
the token that contributes most), cost (mean net return above 0 with costs x1.5) and unseen_loss (the same with every
unseen position lost).

Verdict per strategy, first match wins: `unreconciled` (set by the report), `biased` (exclusion rates of the arms more
than 10 points apart), `insufficient` (sample), `inconclusive` (MDE above 3 points or missing, or more than 5 % of the
signal entries unseen), `no_go` (any rule fails), `go_fragile` (all pass, but the break-even risk is below 5 %), `go`.
A go only authorises repeating the test on a new cut. Decimal precision 50, no clock, no I/O.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, Decimal

from .stats import (
    CTX,
    ExclusionStats,
    PairDiff,
    _total,
    bootstrap_ratio_ci,
    day_ratio,
    is_inconclusive,
)

DECISIVE_RATE = Decimal("0.02")                 # operator_rug_rate: the assumed total-loss risk that decides
INFORMATIVE_RATES = (Decimal("0.005"), Decimal("0.01"), Decimal("0.05"))       # published, never decide
FRAGILE_RATE = Decimal("0.05")                  # a go whose break-even risk is below this is labelled fragile
COST_MULTIPLIER = Decimal("1.5")                # decides
INFORMATIVE_COST_MULTIPLIER = Decimal(2)        # published, never decides
BEST_FRACTION = Decimal("0.05")                 # informative
MIN_ENTRIES = 500
MIN_WEEKS = 8                                   # from the cut (`--from`) to `--to`
MAX_WEEKS = 26                                  # the single opening happens at this week at the latest
MIN_DAYS_WITH_ENTRIES = 40
MIN_TOKENS = 30
MAX_TOKEN_SHARE = Decimal("0.10")
MAX_UNSEEN_SHARE = Decimal("0.05")
T_LEVEL = Decimal("0.9875")                     # one-sided 1.25 %: Bonferroni over the two strategies
RULE_NAMES = ("edge", "net", "halves", "top_token", "cost", "unseen_loss")
GO_VERDICTS = ("go", "go_fragile")
ZERO = Decimal(0)


@dataclass(frozen=True)
class RuleResult:
    name: str
    passed: bool
    detail: tuple[tuple[str, str], ...]          # ordered (key, text) pairs: Decimal as text, flags as true/false


def _result(name: str, passed: bool, **detail: object) -> RuleResult:
    return RuleResult(name, passed, tuple((k, _text(v)) for k, v in detail.items()))


def _text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return "none" if value is None else str(value)


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    return None if not values else CTX.divide(_total(values), Decimal(len(values)))


def _slot(diff: PairDiff) -> int:
    """The signal slot: ids are derived from content as '<strategy>|<mint>|<slot>'."""
    return int(diff.signal_id.rsplit("|", 1)[1])


def difference(diff: PairDiff) -> Decimal:
    return diff.diff


def net_return(diff: PairDiff) -> Decimal:
    return diff.ret_signal


# ---------------------------------------------------------------------------------------------- the t limit by days

def t_quantile(p: Decimal, df: int) -> Decimal:
    """Student t quantile by the Cornish-Fisher series (Abramowitz-Stegun 26.7.5): about 1e-3 for df >= 10, and the
    sample rule asks for 40 days. Rounded to 9 places so the text is stable."""
    x = statistics.NormalDist().inv_cdf(float(p))
    v = float(df)
    value = (x + (x**3 + x) / (4 * v) + (5 * x**5 + 16 * x**3 + 3 * x) / (96 * v**2)
             + (3 * x**7 + 19 * x**5 + 17 * x**3 - 15 * x) / (384 * v**3)
             + (79 * x**9 + 776 * x**7 + 1482 * x**5 - 1920 * x**3 - 945 * x) / (92160 * v**4))
    return Decimal(value).quantize(Decimal("1e-9"))


def t_interval_by_days(
    diffs: Sequence[PairDiff], value: Callable[[PairDiff], Decimal] = difference,
) -> tuple[Decimal, Decimal, Decimal] | None:
    """(estimate, lower, upper) of sum(value)/n over UTC-day blocks: the standard error of `day_ratio` and a t margin with
    (days - 1) degrees of freedom. Each limit is one-sided at 1.25 %. None with fewer than two days."""
    by_day: dict[date, list[Decimal]] = {}
    for d in diffs:
        by_day.setdefault(d.day, []).append(value(d))
    found = day_ratio(by_day)
    if found is None:
        return None
    ratio, error = found
    margin = CTX.multiply(t_quantile(T_LEVEL, len(by_day) - 1), error)
    return ratio, CTX.subtract(ratio, margin), CTX.add(ratio, margin)


# -------------------------------------------------------------------------------------------------------- the rules

def _limit_rule(name: str, interval: tuple[Decimal, Decimal, Decimal] | None) -> RuleResult:
    if interval is None:
        return _result(name, False, estimate=None, lower=None)
    return _result(name, interval[1] > 0, estimate=interval[0], lower=interval[1])


def edge_rule(base: Sequence[PairDiff]) -> RuleResult:
    return _limit_rule("edge", t_interval_by_days(base, difference))


def net_rule(base: Sequence[PairDiff]) -> RuleResult:
    return _limit_rule("net", t_interval_by_days(base, net_return))


def halves_rule(base: Sequence[PairDiff]) -> RuleResult:
    """Split by position in the (slot, id) order into two halves of the same size; with an odd count the median entry
    stays out. Each half needs a mean net return above 0."""
    ordered = sorted(base, key=lambda d: (_slot(d), d.signal_id))
    per_half = len(ordered) // 2
    if per_half == 0:
        return _result("halves", False, first=None, second=None, per_half=0)
    first = _mean([d.ret_signal for d in ordered[:per_half]])
    second = _mean([d.ret_signal for d in ordered[len(ordered) - per_half:]])
    return _result("halves", first > 0 and second > 0, first=first, second=second, per_half=per_half)


def top_token_rule(base: Sequence[PairDiff]) -> RuleResult:
    """Without the token with the largest sum of net returns (ties: the first mint) the mean must stay above 0."""
    totals: dict[str, Decimal] = {}
    for d in base:
        totals[d.mint] = CTX.add(totals.get(d.mint, ZERO), d.ret_signal)
    if not totals:
        return _result("top_token", False, token=None, removed=0, mean=None)
    top = min(totals, key=lambda mint: (-totals[mint], mint))
    rest = [d.ret_signal for d in base if d.mint != top]
    mean = _mean(rest)
    return _result("top_token", mean is not None and mean > 0, token=top, removed=len(base) - len(rest), mean=mean)


def _mean_rule(name: str, diffs: Sequence[PairDiff]) -> RuleResult:
    mean = _mean([d.ret_signal for d in diffs])
    return _result(name, mean is not None and mean > 0, mean=mean, n=len(diffs))


def cost_rule(costly: Sequence[PairDiff]) -> RuleResult:
    return _mean_rule("cost", costly)


def unseen_loss_rule(unseen_lost: Sequence[PairDiff]) -> RuleResult:
    return _mean_rule("unseen_loss", unseen_lost)


# ------------------------------------------------------------------------------------------------ sample and numbers

def sample_checks(base: Sequence[PairDiff], span: timedelta) -> dict[str, tuple[object, bool]]:
    """(value, enough) per criterion. `span` is the time from the cut to the end of the range. Reads only identities
    and days, never a return, so the blind check can publish it."""
    days = {d.day for d in base}
    tokens: dict[str, int] = {}
    for d in base:
        tokens[d.mint] = tokens.get(d.mint, 0) + 1
    share = CTX.divide(Decimal(max(tokens.values())), Decimal(len(base))) if base else ZERO
    return {
        "entries": (len(base), len(base) >= MIN_ENTRIES),
        "span_days": (span.days, span >= timedelta(weeks=MIN_WEEKS)),
        "days_with_entries": (len(days), len(days) >= MIN_DAYS_WITH_ENTRIES),
        "tokens": (len(tokens), len(tokens) >= MIN_TOKENS),
        "max_token_share": (share, share <= MAX_TOKEN_SHARE),
    }


def is_sufficient(checks: Mapping[str, tuple[object, bool]]) -> bool:
    return all(ok for _, ok in checks.values())


def day_stats(diffs: Sequence[PairDiff]) -> tuple[int, Decimal]:
    """(days with entries, share of the entries on the busiest day)."""
    per_day: dict[date, int] = {}
    for d in diffs:
        per_day[d.day] = per_day.get(d.day, 0) + 1
    if not per_day:
        return 0, ZERO
    return len(per_day), CTX.divide(Decimal(max(per_day.values())), Decimal(len(diffs)))


def break_even_rate(mean_without_risk: Decimal | None, total_loss: Decimal) -> Decimal | None:
    """The assumed total-loss risk at which the mean net return is 0; 0 when it is not positive even without risk."""
    if mean_without_risk is None:
        return None
    if mean_without_risk <= 0:
        return ZERO
    return CTX.divide(mean_without_risk, CTX.subtract(mean_without_risk, total_loss))


def mean_without_best(base: Sequence[PairDiff]) -> Decimal | None:
    """Informative: the mean net return after dropping the best 5 % of entries (rounded up; ties by id)."""
    ordered = sorted(base, key=lambda d: (-d.ret_signal, d.signal_id))
    removed = int((Decimal(len(ordered)) * BEST_FRACTION).to_integral_value(ROUND_CEILING))
    return _mean([d.ret_signal for d in ordered[removed:]])


def positive_shares(base: Sequence[PairDiff]) -> dict[str, Decimal]:
    """Informative: the largest share of the positive differences held by one token and by one UTC day."""
    by_token: dict[object, Decimal] = {}
    by_day: dict[object, Decimal] = {}
    for d in base:
        if d.diff > 0:
            by_token[d.mint] = CTX.add(by_token.get(d.mint, ZERO), d.diff)
            by_day[d.day] = CTX.add(by_day.get(d.day, ZERO), d.diff)
    total = _total(list(by_token.values()))

    def largest(found: Mapping[object, Decimal]) -> Decimal:
        return max((CTX.divide(v, total) for v in found.values()), default=ZERO)

    return {"token": largest(by_token), "day": largest(by_day)}


# --------------------------------------------------------------------------------------------- assessment and verdict

@dataclass(frozen=True)
class Assessment:
    strategy: str
    n_entries: int
    n_days: int
    max_day_share: Decimal
    mean_signal_net: Decimal | None              # base: 2 % assumed risk, normal costs
    difference_t: tuple[Decimal, Decimal, Decimal] | None
    net_t: tuple[Decimal, Decimal, Decimal] | None
    bootstrap_ci: tuple[Decimal, Decimal, Decimal] | None  # of the difference: a published control, never decides
    rules: tuple[RuleResult, ...]
    sample: Mapping[str, tuple[object, bool]]
    biased: bool
    unseen_share: Decimal
    break_even: Decimal | None

    @property
    def insufficient(self) -> bool:
        return not is_sufficient(self.sample)


def assess_strategy(
    strategy: str, *, base: Sequence[PairDiff], costly: Sequence[PairDiff], unseen_lost: Sequence[PairDiff],
    break_even: Decimal | None, unseen_share: Decimal, exclusion: ExclusionStats, span: timedelta, seed: int,
    bootstrap: int = 10000,
) -> Assessment:
    n_days, max_share = day_stats(base)
    rules = (edge_rule(base), net_rule(base), halves_rule(base), top_token_rule(base), cost_rule(costly),
             unseen_loss_rule(unseen_lost))
    return Assessment(
        strategy=strategy, n_entries=len(base), n_days=n_days, max_day_share=max_share,
        mean_signal_net=_mean([d.ret_signal for d in base]), difference_t=t_interval_by_days(base, difference),
        net_t=t_interval_by_days(base, net_return),
        bootstrap_ci=bootstrap_ratio_ci(base, seed=seed, strategy=strategy, resamples=bootstrap) if base else None,
        rules=rules, sample=sample_checks(base, span), biased=exclusion.biased, unseen_share=unseen_share,
        break_even=break_even)


def verdict_for(assessment: Assessment, mde: Decimal | None) -> str:
    if assessment.biased:
        return "biased"
    if assessment.insufficient:
        return "insufficient"
    if mde is None or is_inconclusive(mde) or assessment.unseen_share > MAX_UNSEEN_SHARE:
        return "inconclusive"
    if not all(rule.passed for rule in assessment.rules):
        return "no_go"
    if assessment.break_even is None or assessment.break_even < FRAGILE_RATE:
        return "go_fragile"
    return "go"


def overall_verdict(verdicts: Mapping[str, str]) -> tuple[str, tuple[str, ...]]:
    """(verdict, strategies it is a go for). A go, fragile or not, is only for the strategies that earned it."""
    wins = tuple(sorted(name for name, verdict in verdicts.items() if verdict in GO_VERDICTS))
    if wins:
        return ("go" if any(verdicts[name] == "go" for name in wins) else "go_fragile"), wins
    for verdict in ("biased", "insufficient", "inconclusive"):
        if verdict in verdicts.values():
            return verdict, ()
    return ("no_go", ()) if verdicts else ("insufficient", ())
