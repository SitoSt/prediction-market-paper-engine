"""The evaluation documents (preregistration v2): the blind check, the report with its hash, one JSON line per signal.

Contract:
- two stages. `build_check` is the weekly blind review: counts, coverage, exclusions, sample and MDE, and whether the
  single opening is due. It never holds a return of a signal, nor anything derived from one. `build_report` opens the
  signals' returns; the command only builds it from a check that ordered the opening, over the same copy and range;
- both are pure functions of the evaluation: no clock, no paths, no environment. The same copy and options give the
  same bytes; the `*_sha256` of a document is the sha256 of its canonical JSON WITHOUT that field. Decimal is text
  (never a float), keys are sorted, every counter lists all its keys;
- the verdict is computed HERE (the command never states one), see `discard.py`. When the conciliation with the run is
  missing or not exact every verdict is `unreconciled` (never a go);
- the MDE of each strategy comes from its shadows' returns alone (the signal's returns are never passed to it). Its
  input is written to one file keyed by strategy, with its hashes in the check;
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

from ..models import usd
from ..strategies_v2 import NULL_TAG
from .coverage import coverage_table, filter_by_coverage, on_trusted_days
from .discard import (
    COST_MULTIPLIER,
    DECISIVE_RATE,
    INFORMATIVE_COST_MULTIPLIER,
    INFORMATIVE_RATES,
    MAX_WEEKS,
    MIN_WEEKS,
    Assessment,
    assess_strategy,
    break_even_rate,
    is_sufficient,
    mean_without_best,
    overall_verdict,
    positive_shares,
    sample_checks,
    verdict_for,
)
from .reconcile import EVALUATED_STRATEGIES
from .run import LOSS_POLICY, PASS_A_VERSION, POLICIES, Evaluation, atomic_write_text
from .sensitivity import (
    coverage_included_summary,
    liquidity_key,
    mean_with_network_fee,
    move_key,
    no_lock_summary,
    not_traded_zero_summary,
    summarize,
    tercile_summaries,
    total_loss_shares,
    unseen_share,
    unseen_views,
    usd_summary,
)
from .shadows import SHADOW_TAG
from .stats import (
    BOOTSTRAP_TAG,
    CTX,
    PairDiff,
    SignalPair,
    _total,
    bootstrap_ratio_ci,
    build_pair_diffs,
    classify_pairs,
    exclusion_stats,
    expected_return,
    is_inconclusive,
    mde_from_shadows,
    state_counts,
)

SCHEMA = "edge-report-2"
CHECK_SCHEMA = "edge-check-1"
CHECK_FILE = "blind_check.json"
REGISTRY_FILE = "evaluation-v2-opened.json"      # in the data directory: one opening for the whole version
REPORT_FILE = "edge_report.json"
SIGNALS_FILE = "signals.jsonl"
SHADOW_RETURNS_FILE = "shadow_returns.json"
UNRECONCILED = "unreconciled"                    # every verdict when the conciliation is missing or not exact
RATES = tuple(sorted((DECISIVE_RATE, *INFORMATIVE_RATES)))
INFORMATIVE_NETWORK_FEE = Decimal("0.001")
STALE_AFTER = timedelta(hours=24)                # a copy whose last row is older than this does not reach `--to`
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
    "assumed_risk": (
        "The total-loss risk is an assumed expected value per entry, not a draw per pool as in the live engine, and it "
        "comes on top of the losses already in the series. If the hidden risk were 5 %, a losing strategy could pass."),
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
        "Impact comes from a constant-product pool model; the fees are assumptions, hence costs x1.5 decide."),
    "volatility": "Part of the signal's edge can be exposure to volatility: see the tercile sensitivities.",
    "few_blocks": (
        "Two to six months can be a single market regime and the days are few independent blocks: a go only authorises "
        "repeating the test on a new cut."),
    "size": "The result only holds for entries of the configured size; it says nothing about larger ones.",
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


def _strategy_counts(pairs: Sequence[SignalPair], trusted: Sequence[SignalPair]) -> dict[str, object]:
    """Counts over every signal of a strategy; the exclusion rates, which decide, only over the trusted days."""
    judged = [p for p in pairs if p.state in ("valid", "too_few_shadows", "signal_no_entry")]
    exclusion = exclusion_stats(trusted)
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


def _first_shadow_returns(pairs: Sequence[SignalPair]) -> dict[str, list[Decimal]]:
    """Per ISO day, the net return at the deciding risk of the first valid shadow (lowest rank) of each valid pair.
    Nothing of the signal."""
    found: dict[str, list[Decimal]] = {}
    for pair in pairs:
        first = min((s for s in pair.shadows if s.valid), key=lambda s: s.pick.rank)
        found.setdefault(pair.entry.day.isoformat(), []).append(expected_return(first.result, DECISIVE_RATE))
    return {day: sorted(found[day]) for day in sorted(found)}


def _mde(pairs: Sequence[SignalPair]) -> tuple[dict[str, object], dict[str, list[Decimal]]]:
    """(the MDE block of ONE strategy, the shadow returns it was computed from). `pairs` are that strategy's only."""
    returns = _first_shadow_returns(pairs)
    block = {"value": mde_from_shadows(returns), "n_signals": sum(len(day) for day in returns.values()),
             "shadow_returns_sha256": sha256_text(canonical_json(returns))}
    return block, returns


def _setting_text(value: object) -> str | None:
    """A setting as report text; an unset one (None, e.g. `v2_null_seed`) stays null instead of the text "None"."""
    return None if value is None else str(value)


def _sample_block(checks: Mapping[str, tuple[object, bool]]) -> dict[str, object]:
    return {name: {"value": value, "enough": ok} for name, (value, ok) in checks.items()}


def _assessment(a: Assessment, verdict: str) -> dict[str, object]:
    return {
        "verdict": verdict, "n_entries": a.n_entries, "n_days": a.n_days, "max_day_share": a.max_day_share,
        "mean_signal_net": a.mean_signal_net, "difference_t": a.difference_t, "net_t": a.net_t,
        "bootstrap_ci": a.bootstrap_ci, "insufficient": a.insufficient, "biased": a.biased,
        "unseen_share": a.unseen_share, "break_even_risk": a.break_even, "sample": _sample_block(a.sample),
        "rules": {r.name: {"passed": r.passed, "detail": dict(r.detail)} for r in a.rules},
    }


def _signal_line(pair: SignalPair) -> str:
    record = pair.entry.record
    by_rate: dict[Decimal, object] = {}
    for rate in RATES:
        if pair.signal.ret is None:
            by_rate[rate] = None
            continue
        rets = [expected_return(s.result, rate) for s in pair.shadows if s.valid]
        mine = expected_return(pair.signal, rate)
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
                     "ret": None if s.result.ret is None else expected_return(s.result, DECISIVE_RATE)}
                    for s in pair.shadows],
    })


# --------------------------------------------------------------------------------------- what both documents share

def _meta(evaluation: Evaluation, settings: MemecoinSettings, schema: str) -> dict[str, object]:
    options = evaluation.options
    return {
        "source_sha256": evaluation.source_sha256, "series_sha256": evaluation.series_sha256,
        "code_commit": options.code_commit, "last_row_at": evaluation.last_row_at, "from": options.start, "to": options.end,
        "snapshot_ids": {"first": evaluation.first_snapshot_id, "last": evaluation.last_snapshot_id},
        "series_rows": evaluation.series_rows, "late_rows": evaluation.late_rows,
        "versions": {"strategies": dict(evaluation.strategy_versions), "pass_a": PASS_A_VERSION,
                     "report_schema": schema, "schema_version": SCHEMA_VERSION,
                     "tags": {"shadow": SHADOW_TAG, "bootstrap": BOOTSTRAP_TAG, "null": NULL_TAG}},
        "settings": {"fingerprint": evaluation.settings_fingerprint,
                     "values": {name: _setting_text(getattr(settings, name)) for name in REPORT_SETTINGS}},
        "options": {"seed": options.seed, "k": options.k, "min_candidates": options.min_candidates,
                    "bootstrap": options.bootstrap, "run_id": options.run_id},
    }


def _is_exact(evaluation: Evaluation) -> bool:
    return evaluation.reconciliation is not None and evaluation.reconciliation.exact


def _signed(document: dict[str, object], field: str) -> tuple[dict[str, object], str]:
    plain = jsonable(document)                                  # JSON-ready: what is hashed is what is written
    digest = sha256_text(canonical_json(plain))
    plain[field] = digest                                       # type: ignore[index]
    return plain, digest                                        # type: ignore[return-value]


# ------------------------------------------------------------------------------------------------- the blind check

@dataclass(frozen=True)
class Check:
    document: dict[str, object]                  # what blind_check.json holds, `check_sha256` included
    check_sha256: str
    shadow_returns: str                          # exact text of shadow_returns.json, keyed by strategy: the MDEs' input

    @property
    def open_now(self) -> bool:
        return self.document["decision"]["open_now"] is True     # type: ignore[index]


def build_check(evaluation: Evaluation, settings: MemecoinSettings) -> Check:
    """The weekly blind review. The opening is due when both strategies have their sample and an MDE within the limit
    the conciliation is exact and the copy reaches `--to`, or at the last week whatever they have."""
    options = evaluation.options
    span = options.end - options.start
    pairs = list(evaluation.pairs)
    covered = filter_by_coverage(pairs, evaluation.coverage)
    strategies: dict[str, object] = {}
    returns_by_strategy: dict[str, object] = {}
    ready: dict[str, bool] = {}
    for strategy in EVALUATED_STRATEGIES:
        mine, kept = _by_strategy(pairs, strategy), _by_strategy(covered.pairs, strategy)
        checks = sample_checks(build_pair_diffs(kept, rug_rate=DECISIVE_RATE), span)
        mde, returns_by_strategy[strategy] = _mde(kept)
        ready[strategy] = is_sufficient(checks) and mde["value"] is not None and not is_inconclusive(mde["value"])  # type: ignore[arg-type]
        strategies[strategy] = {"ready": ready[strategy], "sample": _sample_block(checks), "mde": mde,
                                "counts": _strategy_counts(mine, on_trusted_days(mine, evaluation.coverage))}
    shadow_returns = canonical_json(returns_by_strategy)
    last_week = span >= timedelta(weeks=MAX_WEEKS)
    reaches_end = evaluation.last_row_at is not None and evaluation.last_row_at >= options.end - STALE_AFTER
    found = evaluation.reconciliation
    document, digest = _signed({
        "schema": CHECK_SCHEMA,
        "meta": {**_meta(evaluation, settings, CHECK_SCHEMA), "shadow_returns_sha256": sha256_text(shadow_returns)},
        "strategies": strategies,
        "coverage": {"days": coverage_table(evaluation.coverage), "excluded_days": dict(covered.excluded_days),
                     "excluded_pairs": dict(covered.excluded_pairs)},
        "reconciliation": None if found is None else {
            "run_id": found.run_id, "exact": found.exact, "n_run": found.n_run, "n_evaluator": found.n_evaluator,
            "n_matched": found.n_matched, "warnings": found.warnings},
        "decision": {"open_now": last_week or (all(ready.values()) and _is_exact(evaluation) and reaches_end),
                     "last_week": last_week, "copy_reaches_end": reaches_end,
                     "min_weeks": MIN_WEEKS, "max_weeks": MAX_WEEKS},
    }, "check_sha256")
    return Check(document, digest, shadow_returns)


def write_check(check: Check, out: Path) -> tuple[Path, Path]:
    """Write `blind_check.json` and `shadow_returns.json` into `out` (created if needed); nothing else."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    check_path, returns_path = out / CHECK_FILE, out / SHADOW_RETURNS_FILE
    atomic_write_text(returns_path, check.shadow_returns)       # no trailing newline: the hash is of these bytes
    atomic_write_text(check_path, canonical_json(check.document) + "\n")
    return check_path, returns_path


class OpeningRefused(ValueError):
    """The signals' returns must not be opened: no check ordered it, it does not match, or it was already done."""


def load_check(path: Path) -> dict[str, object]:
    """A written check whose hash matches its content and that orders the opening."""
    path = Path(path)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        found = document.pop("check_sha256")
        intact = document["schema"] == CHECK_SCHEMA and sha256_text(canonical_json(document)) == found
        due = document["decision"]["open_now"] is True
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise OpeningRefused(f"{path} is not a readable blind check: {exc}") from exc
    if not intact:
        raise OpeningRefused(f"{path} does not match its own hash: it was edited or damaged")
    if not due:
        raise OpeningRefused(f"{path} does not order the opening yet: keep collecting")
    return {**document, "check_sha256": found}


def verify_same_evaluation(check: Mapping[str, object], evaluation: Evaluation, settings: MemecoinSettings) -> None:
    """The opening must use the check's copy, range, run, options, settings and code, or it is a different test."""
    before = check["meta"]
    now = jsonable(_meta(evaluation, settings, CHECK_SCHEMA))
    different = sorted(name for name, value in now.items() if before.get(name) != value)   # type: ignore[union-attr]
    if different:
        raise OpeningRefused(f"the opening differs from the check in: {', '.join(different)}")


def begin_opening(registry: Path, check: Mapping[str, object], out: Path) -> None:
    """Record, BEFORE any return of a signal is built, that the single opening of this version started.

    A registered opening is final, with one exception: the same check into the same `--out` while that directory has no
    report, i.e. a process that died without writing it."""
    registry, out = Path(registry), Path(out).resolve()
    mine = {"check_sha256": check["check_sha256"], "out": str(out)}
    if registry.exists():
        try:
            found = json.loads(registry.read_text(encoding="utf-8"))
        except ValueError:
            found = None
        if found != mine:
            raise OpeningRefused(f"{registry} says the returns were already opened: only the first report is valid")
    if (out / REPORT_FILE).exists():
        raise OpeningRefused(f"{out / REPORT_FILE} already exists: the returns were already opened")
    registry.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(registry, canonical_json(mine) + "\n")


@dataclass(frozen=True)
class Report:
    document: dict[str, object]                  # what edge_report.json holds, `report_sha256` included
    report_sha256: str
    signals: tuple[str, ...]                     # the lines of signals.jsonl
    signals_sha256: str


def build_report(evaluation: Evaluation, settings: MemecoinSettings, *, check_sha256: str | None = None) -> Report:
    options = evaluation.options
    span = options.end - options.start
    pairs = list(evaluation.pairs)
    reconciled = _is_exact(evaluation)
    covered = filter_by_coverage(pairs, evaluation.coverage)
    signal_lines = tuple(_signal_line(p) for p in pairs)
    signals_sha256 = sha256_text("".join(line + "\n" for line in signal_lines))
    total_loss = -CTX.divide(usd(settings.entry_size_sol) + usd(settings.network_fee_sol) + usd(settings.account_deposit_sol),
                             usd(settings.entry_size_sol))

    results: dict[str, object] = {}
    assessments: dict[str, object] = {}
    counts: dict[str, object] = {}
    mde: dict[str, object] = {}
    unseen: dict[str, object] = {}
    verdicts: dict[str, str] = {}
    sensitivities: dict[str, object] = {}
    for strategy in EVALUATED_STRATEGIES:
        mine, kept = _by_strategy(pairs, strategy), _by_strategy(covered.pairs, strategy)
        trusted = on_trusted_days(mine, evaluation.coverage)
        counts[strategy] = _strategy_counts(mine, trusted)
        mde[strategy], _ = _mde(kept)
        by_rate = {rate: build_pair_diffs(kept, rug_rate=rate) for rate in RATES}
        results[strategy] = {rate: _rate_block(diffs, seed=options.seed, strategy=strategy, bootstrap=options.bootstrap)
                             for rate, diffs in by_rate.items()}
        base = by_rate[DECISIVE_RATE]
        by_policy = {
            name: build_pair_diffs(
                filter_by_coverage([p for p in _classified(evaluation, name) if p.entry.record.strategy == strategy],
                                   evaluation.coverage).pairs, rug_rate=DECISIVE_RATE)
            for name in POLICIES}
        assessment = assess_strategy(
            strategy, base=base, costly=build_pair_diffs(kept, rug_rate=DECISIVE_RATE, cost_multiplier=COST_MULTIPLIER),
            unseen_lost=by_policy[LOSS_POLICY],
            break_even=break_even_rate(summarize(build_pair_diffs(kept, rug_rate=Decimal(0)))["mean_signal"], total_loss),  # type: ignore[arg-type]
            unseen_share=unseen_share(kept), exclusion=exclusion_stats(trusted), span=span, seed=options.seed,
            bootstrap=options.bootstrap)
        verdicts[strategy] = (verdict_for(assessment, mde[strategy]["value"])     # type: ignore[index]
                              if reconciled else UNRECONCILED)
        assessments[strategy] = _assessment(assessment, verdicts[strategy])
        unseen[strategy] = unseen_views(kept, DECISIVE_RATE)
        records = {p.entry.record.signal_id: p.entry.record for p in kept}
        sensitivities[strategy] = {
            "costs_x2": summarize(build_pair_diffs(kept, rug_rate=DECISIVE_RATE, cost_multiplier=INFORMATIVE_COST_MULTIPLIER)),
            "network_fee_0.001": mean_with_network_fee(
                base, fee=INFORMATIVE_NETWORK_FEE, base_fee=usd(settings.network_fee_sol), size=usd(settings.entry_size_sol),
                rate=DECISIVE_RATE),
            "without_best_5pct": mean_without_best(base),
            "positive_difference_shares": positive_shares(base),
            "no_lock": no_lock_summary([i for i in evaluation.inputs if i.entry.record.strategy == strategy],
                                       options.end, DECISIVE_RATE, evaluation.coverage),
            "not_traded_is_zero": not_traded_zero_summary(mine, DECISIVE_RATE),
            "low_coverage_days_included": coverage_included_summary([p for p in mine if p.state == "valid"], DECISIVE_RATE),
            "liquidity_terciles": tercile_summaries(base, records, liquidity_key),
            "move_24h_terciles": tercile_summaries(base, records, move_key),
            "unseen_policy": {name: summarize(diffs) for name, diffs in by_policy.items()},
            "total_loss_shares": total_loss_shares(kept),
            "usd": usd_summary(kept),
        }
    verdict, go_for = overall_verdict(verdicts) if reconciled else (UNRECONCILED, ())

    document, digest = _signed({
        "schema": SCHEMA,
        "meta": {**_meta(evaluation, settings, SCHEMA), "signals_sha256": signals_sha256, "check_sha256": check_sha256},
        "counts": {"states": state_counts(pairs), "signals": len(pairs), "by_strategy": counts},
        "coverage": {"days": coverage_table(evaluation.coverage), "excluded_days": dict(covered.excluded_days),
                     "excluded_pairs": dict(covered.excluded_pairs)},
        "results": results,
        "assessment": assessments,
        "unseen_forms": unseen,
        "fill_delay": _fill_delays(pairs),
        "sensitivities": sensitivities,
        "mde": mde,
        "verdict": {"overall": verdict, "go_for": go_for, "per_strategy": verdicts, "reconciled": reconciled,
                    "note": "Computed by the report from the preregistered criteria. A go only authorises repeating the "
                            "test on a new cut."},
        "reconciliation": evaluation.reconciliation,
        "limits": LIMITS,
    }, "report_sha256")
    return Report(document, digest, signal_lines, signals_sha256)


def _classified(evaluation: Evaluation, policy: str) -> list[SignalPair]:
    return classify_pairs(evaluation.inputs_by_policy[policy], end_at=evaluation.options.end)


def write_outputs(report: Report, out: Path) -> tuple[Path, Path]:
    """Write `edge_report.json` and `signals.jsonl` into `out` (created if needed); nothing else. The report goes last."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    report_path, signals_path = out / REPORT_FILE, out / SIGNALS_FILE
    atomic_write_text(signals_path, "".join(line + "\n" for line in report.signals))
    atomic_write_text(report_path, canonical_json(report.document) + "\n")       # each one: temporary file, then rename
    return report_path, signals_path


def report_hash_of_file(path: Path) -> str:
    """Recompute `report_sha256` from a written report: the hash of its canonical JSON without that field."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    document.pop("report_sha256")
    return sha256_text(canonical_json(document))
