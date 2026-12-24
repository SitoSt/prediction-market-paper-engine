"""The evaluation report (plan D, spec section 7): canonical JSON with its hash, and one JSON line per signal.

Contract:
- `build_report(evaluation, settings)` is a pure function of the evaluation: no clock, no paths, no environment. The
  same copy and options give the same bytes; `report_sha256` is the sha256 of the canonical JSON of the report WITHOUT
  that field. Decimal is text (never a float), keys are sorted, every counter lists all its keys;
- the prior verdict is computed HERE (the command never states one): per strategy `insufficient`, `inconclusive`,
  `no_go` or `go` (see `discard.py`), and an overall one. When a conciliation with a run was requested and is not
  exact, `verdict.reconciled` is False and every verdict is `unreconciled` (never a `go`);
- the MDE is computed ONCE PER STRATEGY, from that strategy's shadows' returns alone (the signal's returns are never
  passed to it), each with its own seed stream (`mde_seed`); each strategy's verdict uses its own MDE. The input is
  written to one file keyed by strategy; the hash of each strategy's part and of the whole file are published so they
  can be committed before the signal's returns are opened;
- only pairs on trusted days (R12) feed the statistics; the other states and the excluded days are counted.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path

from prediction_engine.config import MemecoinSettings
from prediction_engine.storage.database import SCHEMA_VERSION

from ..strategies_v2 import NULL_TAG
from .coverage import coverage_table, filter_by_coverage
from .discard import (
    COST_MULTIPLIER,
    DECISIVE_RATE,
    STRESS_RATE,
    Assessment,
    assess_strategy,
    overall_verdict,
    verdict_for,
)
from .position import position_return
from .reconcile import EVALUATED_STRATEGIES
from .rug import RUG_TAG
from .run import PASS_A_VERSION, POLICIES, Evaluation, atomic_write_text
from .sensitivity import (
    coverage_included_summary,
    liquidity_key,
    move_key,
    no_lock_summary,
    not_traded_zero_summary,
    summarize,
    tercile_summaries,
    unseen_views,
    usd_summary,
)
from .shadows import SHADOW_TAG
from .stats import (
    BOOTSTRAP_TAG,
    CTX,
    MDE_PICK_TAG,
    PairDiff,
    SignalPair,
    _total,
    bootstrap_ratio_ci,
    build_pair_diffs,
    classify_pairs,
    exclusion_stats,
    mde_from_shadows,
    state_counts,
)

SCHEMA = "edge-report-1"
REPORT_FILE = "edge_report.json"
SIGNALS_FILE = "signals.jsonl"
SHADOW_RETURNS_FILE = "shadow_returns.json"
UNRECONCILED = "unreconciled"                    # the verdict of every strategy when the conciliation is not exact
REPORT_SETTINGS = (
    "entry_size_sol", "capital_sol", "account_deposit_sol", "network_fee_sol", "dex_fee_rate", "latency_seconds",
    "max_slippage", "entry_max_price_deviation", "max_size_liquidity_fraction", "operator_rug_rate",
    "universe_min_liquidity_usd", "reference_max_age_seconds", "coverage_max_age_seconds", "plan_stop_pct",
    "plan_partial_at_pct", "plan_partial_fraction", "plan_trailing_pct", "plan_cap_pct", "plan_max_hold_seconds",
    "plan_max_hold_after_partial_seconds", "reentry_cooldown_seconds", "dense_sample_seconds", "sparse_sample_seconds",
    "v2_null_seed",
)
LIMITS = {
    "entry_delay": (
        "Entry about 300 s after the signal (first row of the next slot) against about 30 s live, and exits evaluated "
        "once per slot against about every 30 s live: offline returns are not the operator's."),
    "no_portfolio": (
        "No portfolio effects (cash, risk budget, the 20 % halt) and no real verification state: the unseen rule is a "
        "stand-in and its surcharge mode is optimistic against a confirmed dead coin."),
    "rug_per_entry": (
        "The rug is drawn per entry with nested thresholds, not per pool as the live engine does; the pool mode exists "
        "only for the parity test."),
    "universe_only": "Rows the operator had outside the universe are discarded in both arms.",
    "insertion_order": (
        "The first row of a slot follows insertion order, like the live feed; a clock that goes backwards can reorder "
        "rows."),
    "drift": "Version or settings drift against the run is only warned about by the conciliation; it does not fail it.",
    "censoring": (
        "Entries with less than 48 h of later data are excluded in both arms: possible bias at the end of the range."),
    "price_deviation": (
        "price_deviation above 5 % is one-sided: it drops signals that keep rising and biases against the breakout "
        "(conservative); it is counted per strategy."),
    "stop_gap": "A stop with a gap fills at the price of the next row and never better than its level (capped).",
    "unseen_mix": (
        "From the series alone, a pool migration, a lost DexScreener pair and a slow rug cannot be told apart: all of "
        "them show up as a silence."),
    "cost_model": (
        "Impact comes from a constant-product pool model; the 2 % rug is an assumption, hence 5 % and costs x1.5 decide."),
    "volatility": "Part of the signal's edge can be exposure to volatility: see the tercile sensitivities.",
    "few_blocks": (
        "About 28 independent day blocks: the percentile interval covers less than nominal; halves and the t interval "
        "are controls."),
    "sale_price": "The v2 engine's sale price_usd is net of fee and capped; the evaluator uses the quote amounts.",
}


# ------------------------------------------------------------------------------------------------- canonical JSON

def jsonable(value: object) -> object:
    """Plain JSON data from the report's values; floats are refused so no number can lose digits."""
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        raise TypeError("the report holds no floats: use Decimal")
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return jsonable(value.value)
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: jsonable(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {str(jsonable(key)): jsonable(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted(jsonable(item) for item in value)
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    raise TypeError(f"cannot put {type(value).__name__} in the report")


def canonical_json(value: object) -> str:
    return json.dumps(jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------------------------------------------- pieces

def _by_strategy(pairs: Sequence[SignalPair], strategy: str) -> list[SignalPair]:
    return [p for p in pairs if p.entry.record.strategy == strategy]


def _count_by(values: Sequence[str | None]) -> dict[str, int]:
    found: dict[str, int] = {}
    for value in values:
        if value is not None:
            found[value] = found.get(value, 0) + 1
    return dict(sorted(found.items()))


def _median(values: Sequence[Decimal]) -> Decimal | None:
    ordered = sorted(values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else CTX.divide(ordered[middle - 1] + ordered[middle], Decimal(2))


def _seconds(delta: timedelta) -> Decimal:
    return Decimal(delta // timedelta(microseconds=1)) / Decimal(1_000_000)


def _delay(values: Sequence[Decimal]) -> dict[str, object]:
    return {"n": len(values), "min": min(values, default=None), "median": _median(values),
            "max": max(values, default=None)}


def _fill_delays(pairs: Sequence[SignalPair]) -> dict[str, object]:
    signal: list[Decimal] = []
    shadow: list[Decimal] = []
    for pair in pairs:
        decided = pair.entry.record.decided_at
        if pair.signal.entry_at is not None:
            signal.append(_seconds(pair.signal.entry_at - decided))
        shadow.extend(_seconds(s.result.entry_at - decided) for s in pair.shadows if s.result.entry_at is not None)
    return {"signal_seconds": _delay(signal), "shadow_seconds": _delay(shadow)}


def _strategy_counts(pairs: Sequence[SignalPair]) -> dict[str, object]:
    judged = [p for p in pairs if p.state in ("valid", "too_few_shadows", "signal_no_entry")]
    exclusion = exclusion_stats(pairs)
    return {
        "signals": len(pairs),
        "states": state_counts(pairs),
        "signal_rejections": _count_by([p.exclusion_reason for p in pairs if p.state == "signal_no_entry"]),
        "shadow_rejections": _count_by([s.result.reject_reason for p in judged for s in p.shadows
                                        if s.result.ret is None and not s.censored]),
        "censored_signals": sum(1 for p in pairs if p.state == "censored"),
        "censored_shadows": exclusion.shadow_censored,
        "exclusion": exclusion,
    }


def _rate_block(diffs: Sequence[PairDiff], *, seed: int, strategy: str, bootstrap: int) -> dict[str, object]:
    block = dict(summarize(diffs))
    block["ci"] = bootstrap_ratio_ci(diffs, seed=seed, strategy=strategy, resamples=bootstrap) if diffs else None
    return block


def _shadow_returns(pairs: Sequence[SignalPair]) -> dict[str, list[list[Decimal]]]:
    """Per ISO day, per signal, the returns of its valid shadows at the deciding rug rate. Nothing of the signal."""
    found: dict[str, list[list[Decimal]]] = {}
    for pair in pairs:
        rets = sorted(position_return(s.result, rugged=s.rugged_at[DECISIVE_RATE]) for s in pair.shadows if s.valid)
        found.setdefault(pair.entry.day.isoformat(), []).append(rets)
    return {day: sorted(found[day]) for day in sorted(found)}


def mde_seed(seed: int, strategy: str) -> int:
    """The seed of one strategy's MDE: its own deterministic stream, from the run's seed and the strategy's name only
    (`mde_from_shadows` keeps its signature; nothing of any signal enters it)."""
    digest = hashlib.sha256(f"{seed}|{MDE_PICK_TAG}|{strategy}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def _mde(pairs: Sequence[SignalPair], *, seed: int, bootstrap: int,
         ) -> tuple[dict[str, object], dict[str, list[list[Decimal]]]]:
    """(the MDE block of ONE strategy, the shadow returns it was computed from). `pairs` are that strategy's only."""
    returns = _shadow_returns(pairs)
    # a bootstrap over a single day block has no spread: its "SE" would be zero and the MDE meaningless
    usable = sum(1 for signals in returns.values() if any(len(rets) >= 2 for rets in signals)) >= 2
    value = mde_from_shadows(returns, seed=seed, bootstrap=bootstrap) if usable else None
    block = {"value": value, "n_signals": sum(len(s) for s in returns.values()), "seed": seed,
             "shadow_returns_sha256": sha256_text(canonical_json(returns))}
    return block, returns


def _setting_text(value: object) -> str | None:
    """A setting as report text; an unset one (None, e.g. `v2_null_seed`) stays null instead of the text "None"."""
    return None if value is None else str(value)


def _assessment(a: Assessment, verdict: str) -> dict[str, object]:
    return {
        "verdict": verdict, "n_entries": a.n_entries, "n_days": a.n_days, "max_day_share": a.max_day_share,
        "mean_signal_net": a.mean_signal_net, "mean_signal_net_cost15": a.mean_signal_net_cost15, "ci": a.ci,
        "t_interval": a.t_interval, "insufficient": a.insufficient,
        "discards": {d.name: {"triggered": d.triggered, "detail": dict(d.detail)} for d in a.discards},
    }


def _signal_line(pair: SignalPair, rates: Sequence[Decimal]) -> str:
    record = pair.entry.record
    by_rate: dict[Decimal, object] = {}
    for rate in rates:
        if pair.signal.ret is None:
            by_rate[rate] = None
            continue
        rets = [position_return(s.result, rugged=s.rugged_at[rate]) for s in pair.shadows if s.valid]
        mine = position_return(pair.signal, rugged=pair.signal_rugged[rate])
        mean = CTX.divide(_total(rets), Decimal(len(rets))) if rets else None
        by_rate[rate] = {"ret_signal": mine, "ret_shadow_mean": mean,
                         "diff": None if mean is None else CTX.subtract(mine, mean)}
    return canonical_json({
        "signal_id": record.signal_id, "strategy": record.strategy, "mint": record.mint, "day": pair.entry.day,
        "decided_at": record.decided_at, "state": pair.state, "exclusion_reason": pair.exclusion_reason,
        "entry_slot": pair.signal.entry_slot, "exit_at": pair.signal.exit_at, "reasons": pair.signal.reasons,
        "flags": pair.signal.flags, "n_candidates": pair.entry.n_candidates, "n_valid_shadows": pair.n_valid_shadows,
        "by_rate": by_rate,
        "shadows": [{"mint": s.pick.mint, "rank": s.pick.rank, "valid": s.valid, "censored": s.censored,
                     "reject_reason": s.result.reject_reason, "reasons": s.result.reasons,
                     "ret": None if s.result.ret is None else position_return(s.result, rugged=s.rugged_at[DECISIVE_RATE])}
                    for s in pair.shadows],
    })


# ------------------------------------------------------------------------------------------------------ the report

@dataclass(frozen=True)
class Report:
    document: dict[str, object]                  # what edge_report.json holds, `report_sha256` included
    report_sha256: str
    signals: tuple[str, ...]                     # the lines of signals.jsonl
    signals_sha256: str
    shadow_returns: str                          # exact text of shadow_returns.json, keyed by strategy: the MDEs' input


def build_report(evaluation: Evaluation, settings: MemecoinSettings) -> Report:
    options = evaluation.options
    rates = options.rates
    pairs = list(evaluation.pairs)
    reconciled = evaluation.reconciliation is None or evaluation.reconciliation.exact
    covered = filter_by_coverage(pairs, evaluation.coverage)
    signal_lines = tuple(_signal_line(p, rates) for p in pairs)
    signals_sha256 = sha256_text("".join(line + "\n" for line in signal_lines))
    mde: dict[str, object] = {}
    returns_by_strategy: dict[str, object] = {}
    for strategy in EVALUATED_STRATEGIES:                      # one MDE per strategy, from its own shadows only
        mde[strategy], returns_by_strategy[strategy] = _mde(
            _by_strategy(covered.pairs, strategy), seed=mde_seed(options.seed, strategy), bootstrap=options.bootstrap)
    shadow_returns = canonical_json(returns_by_strategy)

    results: dict[str, object] = {}
    assessments: dict[str, object] = {}
    counts: dict[str, object] = {}
    verdicts: dict[str, str] = {}
    sensitivities: dict[str, object] = {}
    biased = False
    for strategy in EVALUATED_STRATEGIES:
        mine, kept = _by_strategy(pairs, strategy), _by_strategy(covered.pairs, strategy)
        counts[strategy] = _strategy_counts(mine)
        exclusion = exclusion_stats(mine)
        biased = biased or exclusion.biased
        by_rate = {rate: build_pair_diffs(kept, rug_rate=rate) for rate in rates}
        results[strategy] = {rate: _rate_block(diffs, seed=options.seed, strategy=strategy, bootstrap=options.bootstrap)
                             for rate, diffs in by_rate.items()}
        costly = build_pair_diffs(kept, rug_rate=DECISIVE_RATE, cost_multiplier=COST_MULTIPLIER)
        assessment = assess_strategy(strategy, base=by_rate[DECISIVE_RATE], stress=by_rate[STRESS_RATE], costly=costly,
                                     exclusion=exclusion, seed=options.seed, bootstrap=options.bootstrap)
        verdicts[strategy] = (verdict_for(assessment, mde[strategy]["value"])     # type: ignore[index]
                              if reconciled else UNRECONCILED)
        assessments[strategy] = _assessment(assessment, verdicts[strategy])
        diffs = by_rate[DECISIVE_RATE]
        records = {p.entry.record.signal_id: p.entry.record for p in kept}
        sensitivities[strategy] = {
            "no_lock": no_lock_summary([i for i in evaluation.inputs if i.entry.record.strategy == strategy],
                                       options.end, DECISIVE_RATE, evaluation.coverage),
            "not_traded_is_zero": not_traded_zero_summary(mine, DECISIVE_RATE),
            "low_coverage_days_included": coverage_included_summary([p for p in mine if p.state == "valid"], DECISIVE_RATE),
            "liquidity_terciles": tercile_summaries(diffs, records, liquidity_key),
            "move_24h_terciles": tercile_summaries(diffs, records, move_key),
            "unseen_policy": {
                name: summarize(build_pair_diffs(
                    filter_by_coverage([p for p in _classified(evaluation, name) if p.entry.record.strategy == strategy],
                                       evaluation.coverage).pairs, rug_rate=DECISIVE_RATE))
                for name in POLICIES},
            "usd": usd_summary(kept),
        }
    verdict, go_for = overall_verdict(verdicts) if reconciled else (UNRECONCILED, ())
    unseen = {strategy: unseen_views(_by_strategy(covered.pairs, strategy), DECISIVE_RATE) for strategy in EVALUATED_STRATEGIES}

    document: dict[str, object] = {
        "schema": SCHEMA,
        "meta": {
            "source_sha256": evaluation.source_sha256, "series_sha256": evaluation.series_sha256,
            "signals_sha256": signals_sha256, "shadow_returns_sha256": sha256_text(shadow_returns),
            "from": options.start, "to": options.end,
            "snapshot_ids": {"first": evaluation.first_snapshot_id, "last": evaluation.last_snapshot_id},
            "series_rows": evaluation.series_rows, "late_rows": evaluation.late_rows,
            "versions": {"strategies": dict(evaluation.strategy_versions), "pass_a": PASS_A_VERSION,
                         "report_schema": SCHEMA, "schema_version": SCHEMA_VERSION,
                         "tags": {"shadow": SHADOW_TAG, "rug": RUG_TAG, "bootstrap": BOOTSTRAP_TAG, "mde": MDE_PICK_TAG,
                                  "null": NULL_TAG}},
            "settings": {"fingerprint": evaluation.settings_fingerprint,
                         "values": {name: _setting_text(getattr(settings, name)) for name in REPORT_SETTINGS}},
            "options": {"seed": options.seed, "k": options.k, "min_candidates": options.min_candidates,
                        "rug_mode": options.rug_mode, "rug_rates": rates, "unseen_mode": options.unseen_mode,
                        "bootstrap": options.bootstrap, "run_id": options.run_id},
            "variants_tried": 1,
        },
        "counts": {"states": state_counts(pairs), "signals": len(pairs), "by_strategy": counts},
        "coverage": {"days": coverage_table(evaluation.coverage), "excluded_days": dict(covered.excluded_days),
                     "excluded_pairs": dict(covered.excluded_pairs)},
        "results": results,
        "assessment": assessments,
        "unseen_forms": unseen,
        "fill_delay": _fill_delays(pairs),
        "sensitivities": sensitivities,
        "mde": mde,
        "verdict": {"prior": verdict, "go_for": go_for, "per_strategy": verdicts, "biased": biased, "reconciled": reconciled,
                    "note": "Computed by the report from the preregistered criteria; the command states no verdict."},
        "reconciliation": evaluation.reconciliation,
        "limits": LIMITS,
    }
    plain = jsonable(document)                                  # JSON-ready: what is hashed is what is written
    digest = sha256_text(canonical_json(plain))
    plain["report_sha256"] = digest                             # type: ignore[index]
    return Report(plain, digest, signal_lines, signals_sha256, shadow_returns)   # type: ignore[arg-type]


def _classified(evaluation: Evaluation, policy: str) -> list[SignalPair]:
    return classify_pairs(evaluation.inputs_by_policy[policy], end_at=evaluation.options.end)


def write_outputs(report: Report, out: Path) -> tuple[Path, Path, Path]:
    """Write `edge_report.json`, `signals.jsonl` and `shadow_returns.json` into `out` (created if needed); nothing else.
    The last one holds exactly what each strategy's MDE was computed from, keyed by strategy, so its sha256
    (`meta.shadow_returns_sha256`, and `mde.<strategy>.shadow_returns_sha256` per part) can be committed before the
    signal's returns are opened."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    report_path, signals_path, returns_path = out / REPORT_FILE, out / SIGNALS_FILE, out / SHADOW_RETURNS_FILE
    atomic_write_text(report_path, canonical_json(report.document) + "\n")       # each one: temporary file, then rename
    atomic_write_text(signals_path, "".join(line + "\n" for line in report.signals))
    atomic_write_text(returns_path, report.shadow_returns)                  # no trailing newline: the hash is of these bytes
    return report_path, signals_path, returns_path


def report_hash_of_file(path: Path) -> str:
    """Recompute `report_sha256` from a written report: the hash of its canonical JSON without that field."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    document.pop("report_sha256")
    return sha256_text(canonical_json(document))
