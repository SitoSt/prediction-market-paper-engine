"""Pairs, day-block statistics and minimum detectable effect of the offline evaluation (plan D).

Pairs: the signal arm is locked per (strategy, mint), one engine per strategy like the operator (no overlap, and 24 h
after the exit); a pair is valid with at least `min_shadows` valid shadows (never replaced); entries without 48 h of data after them are censored in both arms.
A pair gets exactly one state, tested in this order: locked, thin_universe, signal_no_entry, censored,
too_few_shadows, valid. Bootstrap: the block is the UTC day of the signal slot; the statistic is `sum(diff) / n_entries` over the resampled
days (weighted by entries). Days are picked with sha256, never with a PRNG, so the result is bit-for-bit
reproducible and independent of input order; it is a published control and decides nothing (the t limits of
`discard.py`, built on `day_ratio`, do). The assumed total-loss risk is an expected value, never a draw. Decimal precision 50, ROUND_HALF_EVEN. No clock, no I/O.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from typing import TYPE_CHECKING, Literal

from .position import position_return
from .shadows import ShadowPick
from .types import PositionResult, PositionStatus

if TYPE_CHECKING:
    from .collect import SignalEntry

CTX = Context(prec=50, rounding=ROUND_HALF_EVEN)
BOOTSTRAP_TAG = "bootstrap-v2"
INCONCLUSIVE_MDE = Decimal("0.03")
CENSOR_WINDOW = timedelta(hours=48)               # an entry needs 48 h of data after it (council section 5)
LOCK_AFTER_EXIT = timedelta(hours=24)             # the engine's re-entry cooldown, per strategy and coin (section 3)
MIN_VALID_SHADOWS = 10                            # a pair needs at least 10 of its 20 shadows (council section 4)
BIAS_LIMIT = Decimal("0.10")                      # exclusion rates further apart than this mark the verdict biased
PAIR_STATES = ("valid", "locked", "thin_universe", "signal_no_entry", "too_few_shadows", "censored")
FOREVER = datetime.max.replace(tzinfo=UTC)
State = Literal["valid", "locked", "thin_universe", "signal_no_entry", "too_few_shadows", "censored"]


@dataclass(frozen=True)
class PairDiff:
    signal_id: str
    strategy: str
    day: date
    mint: str
    ret_signal: Decimal                          # return in SOL = pnl_sol / size_sol (assumed total-loss risk composed at the requested rate)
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


def day_ratio(by_day: Mapping[date, Sequence[Decimal]]) -> tuple[Decimal, Decimal] | None:
    """(sum(values) / n, its linearised standard error between UTC-day blocks). None with fewer than two days.

    Positions live 24 to 48 h, so neighbouring days share the market's moves: the covariance between consecutive
    calendar days is added to the variance when it is positive, and never subtracted. The order does not matter."""
    blocks = {day: (_total(sorted(values)), len(values)) for day, values in by_day.items() if values}
    if len(blocks) < 2:
        return None
    n = Decimal(sum(count for _, count in blocks.values()))
    ratio = CTX.divide(_total([blocks[day][0] for day in sorted(blocks)]), n)
    errors = {day: CTX.subtract(blocks[day][0], CTX.multiply(ratio, Decimal(blocks[day][1]))) for day in sorted(blocks)}
    own = _total([CTX.power(error, 2) for error in errors.values()])
    shared = _total([CTX.multiply(error, errors[day + timedelta(days=1)]) for day, error in errors.items()
                     if day + timedelta(days=1) in errors])
    spread = CTX.add(own, CTX.multiply(Decimal(2), max(shared, Decimal(0))))
    k = Decimal(len(blocks))
    return ratio, CTX.sqrt(CTX.divide(CTX.multiply(k, spread), CTX.multiply(k - 1, CTX.power(n, 2))))


def mde_from_shadows(
    shadow_returns: Mapping[str, Sequence[Decimal]], *, power_factor: Decimal = Decimal("3.1"),
) -> Decimal | None:
    """MDE of the NET return ~ power_factor * standard error by days (preregistration v2, section 11).

    Takes ONLY shadow returns (ISO day -> the net return of the first valid shadow of each signal): the signal's own
    returns cannot be passed by design. None with fewer than two days."""
    found = day_ratio({date.fromisoformat(day): values for day, values in shadow_returns.items()})
    return None if found is None else CTX.multiply(power_factor, found[1])


def is_inconclusive(mde: Decimal, limit: Decimal = INCONCLUSIVE_MDE) -> bool:
    """True when the MDE exceeds `limit` (3 percentage points per trade): the prior verdict is 'not conclusive'."""
    return mde > limit


def is_censored(entry_at: datetime, end_at: datetime) -> bool:
    """Right censoring: only entries with `entry_at <= end_at - 48 h` count, the same in both arms."""
    return entry_at > end_at - CENSOR_WINDOW


# ------------------------------------------------------------------------------------------------------------- pairs

@dataclass(frozen=True)
class ShadowResult:
    pick: ShadowPick
    result: PositionResult
    censored: bool = False                       # set by `classify_pairs`: entered less than 48 h before the end
    dropped: bool = False                        # set by a sensitivity that leaves this shadow out (e.g. unseen ones)

    @property
    def valid(self) -> bool:
        """Entered, has a return, not censored and not dropped. A shadow that is not valid leaves the mean and is
        never replaced."""
        return self.result.ret is not None and not self.censored and not self.dropped


@dataclass(frozen=True)
class PairInput:
    """What pass B produced for one signal, before the pair rules (lock, validity, censoring) are applied."""
    entry: SignalEntry
    signal: PositionResult
    shadows: tuple[ShadowResult, ...]


@dataclass(frozen=True)
class SignalPair:
    entry: SignalEntry
    signal: PositionResult
    shadows: tuple[ShadowResult, ...]
    state: State
    exclusion_reason: str | None                 # reject code of the signal arm, or the state's name; None when valid
    n_valid_shadows: int


def _entered(result: PositionResult) -> bool:
    return result.status is not PositionStatus.REJECTED


def classify_pairs(
    inputs: Sequence[PairInput], *, end_at: datetime, min_shadows: int = MIN_VALID_SHADOWS, lock: bool = True,
) -> list[SignalPair]:
    """Apply the pair rules to every signal, in (decided_at, signal_id) order. `end_at` is the requested `--to`.

    The lock belongs to the signal arm and to its strategy (the operator runs one engine, with its own cooldown, per
    strategy): a signal that entered holds its coin for its strategy until its exit + 24 h whatever happens to
    its pair later (thin universe, censoring, few shadows), and a locked signal never extends the lock. Shadows are
    never locked. `lock=False` gives the informative "no lock" sensitivity."""
    ordered = sorted(inputs, key=lambda item: (item.entry.record.decided_at, item.entry.record.signal_id))
    locked_until: dict[tuple[str, str], datetime] = {}
    pairs: list[SignalPair] = []
    for item in ordered:
        record, signal = item.entry.record, item.signal
        shadows = tuple(replace(s, censored=s.result.entry_at is not None and is_censored(s.result.entry_at, end_at))
                        for s in item.shadows)
        n_valid = sum(1 for s in shadows if s.valid)
        key = (record.strategy, record.mint)
        if lock and record.decided_at < locked_until.get(key, record.decided_at):
            state: State = "locked"
            reason: str | None = "locked"
        else:
            if _entered(signal):
                locked_until[key] = FOREVER if signal.exit_at is None else signal.exit_at + LOCK_AFTER_EXIT
            if item.entry.status == "thin_universe":
                state, reason = "thin_universe", "thin_universe"
            elif not _entered(signal):
                state, reason = "signal_no_entry", signal.reject_reason
            elif signal.entry_at is not None and is_censored(signal.entry_at, end_at):
                state, reason = "censored", "censored"
            elif n_valid < min_shadows:
                state, reason = "too_few_shadows", "too_few_shadows"
            else:
                state, reason = "valid", None
        pairs.append(SignalPair(item.entry, signal, shadows, state, reason, n_valid))
    return pairs


def state_counts(pairs: Sequence[SignalPair]) -> dict[str, int]:
    """Pairs per state, every state present (zero included), in a fixed order."""
    found = Counter(pair.state for pair in pairs)
    return {state: found.get(state, 0) for state in PAIR_STATES}


@dataclass(frozen=True)
class ExclusionStats:
    """Exclusion rates of both arms over the same signals: those not locked, not thin and not censored.

    signal rate = signals without entry / (without entry + entered); shadow rate = shadows without entry / (without
    entry + entered and not censored). Censored shadows are counted aside, in neither side of the rate."""
    signal_rejected: int
    signal_entered: int
    shadow_rejected: int
    shadow_entered: int
    shadow_censored: int
    signal_rate: Decimal | None
    shadow_rate: Decimal | None
    gap: Decimal | None                          # |signal_rate - shadow_rate|
    biased: bool                                 # gap > 10 percentage points


def _rate(rejected: int, entered: int) -> Decimal | None:
    total = rejected + entered
    return None if total == 0 else CTX.divide(Decimal(rejected), Decimal(total))


def exclusion_stats(pairs: Sequence[SignalPair]) -> ExclusionStats:
    judged = [p for p in pairs if p.state in ("signal_no_entry", "too_few_shadows", "valid")]
    signal_rejected = sum(1 for p in judged if p.state == "signal_no_entry")
    shadow_rejected = shadow_entered = shadow_censored = 0
    for pair in judged:
        for shadow in pair.shadows:
            if shadow.censored:
                shadow_censored += 1
            elif shadow.result.ret is None:
                shadow_rejected += 1
            else:
                shadow_entered += 1
    signal_entered = len(judged) - signal_rejected
    signal_rate, shadow_rate = _rate(signal_rejected, signal_entered), _rate(shadow_rejected, shadow_entered)
    gap = None if signal_rate is None or shadow_rate is None else abs(CTX.subtract(signal_rate, shadow_rate))
    return ExclusionStats(signal_rejected, signal_entered, shadow_rejected, shadow_entered, shadow_censored,
                          signal_rate, shadow_rate, gap, gap is not None and gap > BIAS_LIMIT)


def expected_return(result: PositionResult, rate: Decimal, cost_multiplier: Decimal = Decimal(1)) -> Decimal:
    """`(1 - rate) * return + rate * total loss`: the assumed total-loss risk as an expected value, the same for both
    arms. The cost multiplier scales the legs' costs and never the loss."""
    if not 0 <= rate <= 1:
        raise ValueError(f"the assumed total-loss risk must be between 0 and 1: {rate}")
    value = position_return(result, rugged=False, cost_multiplier=cost_multiplier)
    if value is None:
        raise ValueError("a valid pair arm has no return")
    return CTX.add(CTX.multiply(1 - rate, value), CTX.multiply(rate, result.ret_if_rugged))


def build_pair_diffs(
    pairs: Sequence[SignalPair], *, rug_rate: Decimal, cost_multiplier: Decimal = Decimal(1),
    min_shadows: int = MIN_VALID_SHADOWS,
) -> list[PairDiff]:
    """One `PairDiff` per valid pair with at least `min_shadows` valid shadows: the signal's return minus the mean of
    its valid shadows, with the assumed total-loss risk `rug_rate` and the legs' costs scaled by `cost_multiplier` in BOTH arms."""
    diffs: list[PairDiff] = []
    for pair in pairs:
        if pair.state != "valid" or pair.n_valid_shadows < min_shadows:
            continue
        ret_signal = expected_return(pair.signal, rug_rate, cost_multiplier)
        shadow_rets = [expected_return(s.result, rug_rate, cost_multiplier) for s in pair.shadows if s.valid]
        mean = CTX.divide(_total(shadow_rets), Decimal(len(shadow_rets)))
        record = pair.entry.record
        diffs.append(PairDiff(
            signal_id=record.signal_id, strategy=record.strategy, day=pair.entry.day, mint=record.mint,
            ret_signal=ret_signal, ret_shadow_mean=mean, diff=CTX.subtract(ret_signal, mean),
            n_valid_shadows=len(shadow_rets),
            components={"fee": pair.signal.cost_fee_sol, "red": pair.signal.cost_network_sol,
                        "impact": pair.signal.cost_impact_sol},
        ))
    return diffs
