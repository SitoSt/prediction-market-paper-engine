"""Informative sensitivities of the evaluation (council section 6, last paragraph; preregistration section 13).

Contract: none of these decides anything or adds a degree of freedom; each answers "what if" over the SAME pairs and
the SAME assumed total-loss risk, and returns plain numbers (Decimal or None). Pure: no clock, no I/O. Summaries
are `{"n", "mean_signal", "mean_shadow", "mean_diff"}` over pairs; a mean over nothing is None.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from ..strategies_v2 import SignalRecord
from .coverage import DayCoverage, filter_by_coverage
from .stats import (
    CTX,
    MIN_VALID_SHADOWS,
    PairDiff,
    PairInput,
    SignalPair,
    _total,
    build_pair_diffs,
    classify_pairs,
    expected_return,
)
from .types import PositionResult
from .unseen import unseen_form

ZERO = Decimal(0)
Summary = dict[str, object]


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    return None if not values else CTX.divide(_total(values), Decimal(len(values)))


def summarize(diffs: Sequence[PairDiff]) -> Summary:
    return {"n": len(diffs), "mean_signal": _mean([d.ret_signal for d in diffs]),
            "mean_shadow": _mean([d.ret_shadow_mean for d in diffs]), "mean_diff": _mean([d.diff for d in diffs])}


def no_lock_summary(inputs: Sequence[PairInput], end_at: datetime, rate: Decimal,
                    coverage: Mapping[date, DayCoverage] | None = None) -> Summary:
    """The headline without the per-coin lock (every entry counts, overlapping ones too)."""
    pairs = classify_pairs(inputs, end_at=end_at, lock=False)
    if coverage is not None:
        pairs = list(filter_by_coverage(pairs, coverage).pairs)
    return summarize(build_pair_diffs(pairs, rug_rate=rate))


def coverage_included_summary(pairs: Sequence[SignalPair], rate: Decimal) -> Summary:
    """The headline with the days of low or missing coverage included."""
    return summarize(build_pair_diffs(pairs, rug_rate=rate))


def not_traded_zero_summary(pairs: Sequence[SignalPair], rate: Decimal) -> Summary:
    """Rejected entries count as a return of 0 in BOTH arms. Judged: pairs that are not locked, thin or censored;
    shadows that are censored count for nothing."""
    diffs: list[PairDiff] = []
    for pair in pairs:
        if pair.state not in ("valid", "signal_no_entry", "too_few_shadows"):
            continue
        signal = expected_return(pair.signal, rate) if pair.signal.ret is not None else ZERO
        shadows = [ZERO if s.result.ret is None else expected_return(s.result, rate)
                   for s in pair.shadows if not s.censored and not s.dropped]
        mean = _mean(shadows)
        if mean is None:
            continue
        record = pair.entry.record
        diffs.append(PairDiff(record.signal_id, record.strategy, pair.entry.day, record.mint, signal, mean,
                              CTX.subtract(signal, mean), len(shadows), {}))
    return summarize(diffs)


def liquidity_key(record: SignalRecord) -> Decimal | None:
    return record.liquidity_usd


def move_key(record: SignalRecord) -> Decimal | None:
    """Proxy of the coin's 24 h range: the absolute 24 h price change DexScreener gave (the series has no low)."""
    return None if record.h24_change_pct is None else abs(record.h24_change_pct)


def tercile_summaries(diffs: Sequence[PairDiff], records: Mapping[str, SignalRecord],
                      key: Callable[[SignalRecord], Decimal | None]) -> dict[str, Summary]:
    """low / mid / high by rank of `key` over the signals (ties by id); `unknown` only when some value is None."""
    known = sorted((d for d in diffs if key(records[d.signal_id]) is not None),
                   key=lambda d: (key(records[d.signal_id]), d.signal_id))
    buckets: dict[str, list[PairDiff]] = {"low": [], "mid": [], "high": []}
    for position, diff in enumerate(known):
        buckets[("low", "mid", "high")[position * 3 // len(known)]].append(diff)
    found = {name: summarize(items) for name, items in buckets.items()}
    unknown = [d for d in diffs if key(records[d.signal_id]) is None]
    if unknown:
        found["unknown"] = summarize(unknown)
    return found


def without_unseen(pairs: Sequence[SignalPair], min_shadows: int = MIN_VALID_SHADOWS) -> list[SignalPair]:
    """Valid pairs after dropping every unseen result: a pair whose signal closed by the unseen rule leaves, an unseen
    shadow leaves the mean (never replaced), and a pair left with too few shadows leaves too."""
    kept: list[SignalPair] = []
    for pair in pairs:
        if pair.state != "valid" or unseen_form(pair.signal) is not None:
            continue
        shadows = tuple(replace(s, dropped=True) if unseen_form(s.result) is not None else s for s in pair.shadows)
        n_valid = sum(1 for s in shadows if s.valid)
        if n_valid >= min_shadows:
            kept.append(replace(pair, shadows=shadows, n_valid_shadows=n_valid))
    return kept


def _form_view(results: Sequence[PositionResult], form: str, rate: Decimal) -> dict[str, object]:
    rets = [expected_return(result, rate) for result in results if unseen_form(result) == form]
    return {"n": len(rets), "mean_ret": _mean(rets)}


def unseen_views(pairs: Sequence[SignalPair], rate: Decimal) -> dict[str, object]:
    """The unseen positions of the valid pairs in three forms: total loss, recovered value, and the headline once
    every unseen result is excluded."""
    valid = [p for p in pairs if p.state == "valid"]
    signal_arm = [p.signal for p in valid]
    shadow_arm = [s.result for p in valid for s in p.shadows if s.valid]
    return {
        "total_loss": {"signal": _form_view(signal_arm, "total_loss", rate), "shadow": _form_view(shadow_arm, "total_loss", rate)},
        "recovered": {"signal": _form_view(signal_arm, "surcharge", rate), "shadow": _form_view(shadow_arm, "surcharge", rate)},
        "excluded": summarize(build_pair_diffs(without_unseen(valid), rug_rate=rate)),
    }


def total_loss_shares(pairs: Sequence[SignalPair]) -> dict[str, object]:
    """Share of the entries of each arm that the series itself ended in a total loss, and whether the signals suffer
    more: the assumed risk is the same for both arms, so only this shows a riskier selection."""
    valid = [p for p in pairs if p.state == "valid"]

    def share(results: Sequence[PositionResult]) -> Decimal | None:
        lost = sum(1 for result in results if unseen_form(result) == "total_loss")
        return CTX.divide(Decimal(lost), Decimal(len(results))) if results else None

    signal, shadow = share([p.signal for p in valid]), share([s.result for p in valid for s in p.shadows if s.valid])
    return {"signal": signal, "shadow": shadow,
            "signals_suffer_more": signal is not None and shadow is not None and signal > shadow}


def unseen_share(pairs: Sequence[SignalPair]) -> Decimal:
    """Share of the signal entries of the valid pairs that the unseen rule closed (0 without entries)."""
    valid = [p for p in pairs if p.state == "valid"]
    if not valid:
        return ZERO
    return CTX.divide(Decimal(sum(1 for p in valid if unseen_form(p.signal) is not None)), Decimal(len(valid)))


def mean_with_network_fee(diffs: Sequence[PairDiff], *, fee: Decimal, base_fee: Decimal, size: Decimal,
                          rate: Decimal) -> Decimal | None:
    """The signal's mean net return if every operation had paid `fee` SOL of network cost instead of `base_fee`."""
    if base_fee <= 0:
        return None
    extra = CTX.divide(fee - base_fee, CTX.multiply(base_fee, size))
    return _mean([CTX.subtract(d.ret_signal, CTX.multiply(CTX.multiply(1 - rate, extra), d.components["red"]))
                  for d in diffs])


def usd_summary(pairs: Sequence[SignalPair]) -> dict[str, object]:
    """Informative USD version of the signal arm (no assumed risk composed): proceeds minus spend minus the network fees at the
    rate of each leg, over the spend. Deposit not included."""
    pnls: list[Decimal] = []
    returns: list[Decimal] = []
    for pair in pairs:
        legs = pair.signal.legs
        buys = [leg for leg in legs if leg.side == "buy"]
        if pair.state != "valid" or not buys:
            continue
        proceeds = _total([CTX.subtract(leg.usd_net, CTX.multiply(leg.network_sol, leg.sol_usd))
                           for leg in legs if leg.side == "sell"])
        spend = CTX.add(buys[0].usd_net, CTX.multiply(buys[0].network_sol, buys[0].sol_usd))
        pnl = CTX.subtract(proceeds, spend)
        pnls.append(pnl)
        returns.append(CTX.divide(pnl, buys[0].usd_net))
    return {"n": len(pnls), "mean_pnl_usd": _mean(pnls), "mean_return_usd": _mean(returns)}
