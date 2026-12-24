"""Orchestration of the offline evaluation (plan D): pass A (cached), pass B, pairs, coverage, conciliation.

Contract:
- the backup is read through a scratch copy (`open_source`); nothing is written outside `scratch`;
- pass A (`collect`) is cached in the scratch directory under a key made of the copy's hash, the range, the seed, K,
  the minimum of candidates, the hash of the code, the strategy versions, the schema version and the settings fingerprint. The manifest is
  written LAST and atomically (temporary file, then rename), so a crashed pass A is never reused; a damaged manifest
  is a cache miss;
- pass B evaluates the signal and every shadow with `evaluate_with_unseen` under three unseen policies (0 % surcharge,
  30 % surcharge, total loss); the 30 % one builds the pairs and the total loss has its own deciding rule;
- no rug is simulated here: the assumed total-loss risk is an expected value composed by `stats.expected_return`;
- the result carries no path, clock or secret: the report built from it is a pure function of the copy and the options;
- the hash of the original is checked at the end: `SourceChanged` is raised and nothing else is returned.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sqlite3
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from prediction_engine.config import MemecoinSettings
from prediction_engine.storage.database import SCHEMA_VERSION

from ..models import usd
from ..operator_storage import OperatorStore
from ..replay import settings_fingerprint
from ..simulator import SimConfig
from ..slots import slot_start
from ..strategies_v2 import Breakout24h, DipReversion, SignalRecord
from .collect import CollectResult, SignalEntry, collect
from .coverage import DayCoverage, read_feed_coverage
from .position import _check_latency
from .reconcile import Reconciliation, RunNotFound, reconcile
from .series import SeriesStore
from .shadows import ShadowPick
from .source import open_source
from .stats import PairInput, ShadowResult, SignalPair, classify_pairs
from .types import EvalParams, UnseenPolicy
from .unseen import evaluate_with_unseen

PREREGISTERED_SEED = 20261012
FROZEN_SETTINGS = (                               # preregistration v2, section 14: here the defaults ARE the frozen values
    "plan_stop_pct", "plan_partial_at_pct", "plan_partial_fraction", "plan_trailing_pct", "plan_cap_pct",
    "plan_max_hold_seconds", "plan_max_hold_after_partial_seconds", "reentry_cooldown_seconds", "entry_size_sol",
    "capital_sol", "account_deposit_sol", "network_fee_sol", "dex_fee_rate", "latency_seconds", "max_slippage",
    "entry_max_price_deviation", "max_size_liquidity_fraction", "operator_rug_rate", "universe_min_liquidity_usd",
    "reference_max_age_seconds", "coverage_max_age_seconds", "dense_sample_seconds", "sparse_sample_seconds",
)
FROZEN_OVERRIDES = {"universe_min_holders": 1000}  # preregistered, but off by default in the configuration
PASS_A_VERSION = "pass-a-1"                       # bump when pass A changes what it writes
POLICIES = {                                      # the three unseen policies, by name
    "surcharge_0": UnseenPolicy(mode="surcharge", surcharge=Decimal(0)),
    "surcharge_30": UnseenPolicy(mode="surcharge"),
    "total_loss": UnseenPolicy(mode="total_loss"),
}
MAIN_POLICY = "surcharge_30"
LOSS_POLICY = "total_loss"                         # decides too: rule `unseen_loss`


@dataclass(frozen=True)
class EvalOptions:
    start: datetime                               # `--from`
    end: datetime                                 # `--to`: also the end of the data for the 48 h censoring
    seed: int
    k: int = 20
    min_candidates: int = 10
    bootstrap: int = 10000
    run_id: str | None = None
    code_commit: str | None = None                # commit of the evaluator, as the command found it
    series_batch: int = 1000                      # write-speed knob of the scratch series: never changes the content


@dataclass(frozen=True)
class Evaluation:
    options: EvalOptions
    settings_fingerprint: str
    strategy_versions: tuple[tuple[str, str], ...]
    source_sha256: str
    series_sha256: str
    first_snapshot_id: int | None
    last_snapshot_id: int | None
    series_rows: int
    late_rows: int
    cache_hit: bool                               # informative: never part of the report
    entries: tuple[SignalEntry, ...]
    inputs: tuple[PairInput, ...]                 # pass B under the 30 % surcharge
    inputs_by_policy: dict[str, tuple[PairInput, ...]]
    pairs: tuple[SignalPair, ...]                 # `inputs` after the pair rules
    coverage: dict[date, DayCoverage]
    reconciliation: Reconciliation | None
    last_row_at: datetime | None                  # the newest feed row of the copy: tells a stale copy


# ---------------------------------------------------------------------------------------------------------- pass A

def record_from_json(text: str) -> SignalRecord:
    """Inverse of `to_json(SignalRecord)`; `to_json(record_from_json(t)) == t`."""
    data = json.loads(text)
    values: dict[str, object] = {}
    for field in dataclasses.fields(SignalRecord):
        value = data[field.name]
        if value is not None:
            if field.name == "decided_at":
                value = datetime.fromisoformat(value)
            elif "Decimal" in str(field.type):
                value = Decimal(value)
        values[field.name] = value
    return SignalRecord(**values)                                  # type: ignore[arg-type]


def _entry_to_json(entry: SignalEntry) -> dict[str, object]:
    return {"record": entry.record_json, "status": entry.status, "n_candidates": entry.n_candidates,
            "shadows": [[s.mint, s.pool_address, s.rank, s.sort_key] for s in entry.shadows]}


def _entry_from_json(data: dict[str, object]) -> SignalEntry:
    record = record_from_json(str(data["record"]))
    shadows = tuple(ShadowPick(m, pool, rank, key) for m, pool, rank, key in data["shadows"])   # type: ignore[union-attr]
    return SignalEntry(record, str(data["record"]), slot_start(record.slot).date(), data["status"],  # type: ignore[arg-type]
                       shadows, int(data["n_candidates"]))                                      # type: ignore[arg-type]


def strategy_versions() -> tuple[tuple[str, str], ...]:
    return ((Breakout24h.name, Breakout24h.version), (DipReversion.name, DipReversion.version))


@lru_cache(maxsize=1)
def code_sha256() -> str:
    """Hash of the package's sources: a pass A cached by other code, committed or not, is never reused."""
    digest = hashlib.sha256()
    package = Path(__file__).resolve().parents[2]
    for path in sorted(package.rglob("*.py")):
        digest.update(str(path.relative_to(package)).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def pass_a_key(source_sha256: str, settings: MemecoinSettings, options: EvalOptions) -> str:
    parts = {"v": PASS_A_VERSION, "copy": source_sha256, "from": options.start.isoformat(), "to": options.end.isoformat(),
             "seed": options.seed, "k": options.k, "min_candidates": options.min_candidates,
             "versions": strategy_versions(), "code": code_sha256(), "schema": SCHEMA_VERSION, "settings": settings_fingerprint(settings)}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def atomic_write_text(path: Path, text: str) -> None:
    """Write `text` to `path.tmp` and rename it over `path`: a reader sees the old file or the whole new one, never a
    part. The temporary file is removed when the write or the rename fails."""
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _cached(manifest_path: Path, series_path: Path, options: EvalOptions) -> tuple[CollectResult, SeriesStore] | None:
    """The cached pass A, or None when the manifest is damaged (truncated, not JSON, missing keys) or does not match
    the series: both are a cache miss, never an error."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected = manifest["series_sha256"]
    except (ValueError, KeyError, TypeError, ArithmeticError):    # JSON/Unicode decode errors, bad Decimal text
        return None
    series = SeriesStore(series_path, batch=options.series_batch)
    try:
        if series.content_sha256() == expected:
            entries = tuple(_entry_from_json(item) for item in manifest["entries"])
            return (CollectResult(entries, manifest["rows_added"], manifest["first_snapshot_id"],
                                  manifest["last_snapshot_id"], manifest["late_rows"]), series)
    except (ValueError, KeyError, TypeError, ArithmeticError):    # decimal.InvalidOperation is an ArithmeticError
        pass
    except BaseException:
        series.close()
        raise
    series.close()
    return None


def run_pass_a(settings: MemecoinSettings, source, scratch: Path, source_sha256: str, options: EvalOptions,
               ) -> tuple[CollectResult, SeriesStore, bool]:
    """(result, open series, cache hit). The manifest is the last file written, atomically."""
    key = pass_a_key(source_sha256, settings, options)
    series_path, manifest_path = scratch / f"pass-a-{key}.db", scratch / f"pass-a-{key}.json"
    if manifest_path.exists() and series_path.exists():
        cached = _cached(manifest_path, series_path, options)
        if cached is not None:
            return (*cached, True)
    for stale in (manifest_path, series_path):
        stale.unlink(missing_ok=True)
    series = SeriesStore(series_path, batch=options.series_batch)
    try:
        result = collect(settings, source, series, start=options.start, end=options.end, seed=options.seed,
                         k=options.k, min_candidates=options.min_candidates)
        manifest = {"series_sha256": series.content_sha256(), "rows_added": result.rows_added,
                    "first_snapshot_id": result.first_snapshot_id, "last_snapshot_id": result.last_snapshot_id,
                    "late_rows": result.late_rows, "entries": [_entry_to_json(e) for e in result.entries]}
        atomic_write_text(manifest_path, json.dumps(manifest, sort_keys=True))
    except BaseException:
        series.close()
        raise
    return result, series, False


# ---------------------------------------------------------------------------------------------------------- pass B

def eval_params(settings: MemecoinSettings, options: EvalOptions, policy: UnseenPolicy) -> EvalParams:
    sim = replace(SimConfig.from_settings(settings), rug_rate=usd(settings.operator_rug_rate))
    return EvalParams(settings=settings, sim=sim, rug_mode="entry", unseen=policy, end_at=options.end)


def evaluate_inputs(series: SeriesStore, entries: Sequence[SignalEntry], params: EvalParams) -> tuple[PairInput, ...]:
    """Pass B for every signal: its own position and one per shadow, all anchored on the signal's slot and decision."""
    inputs: list[PairInput] = []
    for entry in entries:
        record = entry.record
        signal = evaluate_with_unseen(series, record.pool_address, record.slot, record.decided_at, record.reason, params)
        shadows = []
        for pick in entry.shadows:
            result = evaluate_with_unseen(series, pick.pool_address, record.slot, record.decided_at, record.reason, params)
            shadows.append(ShadowResult(pick, result))
        inputs.append(PairInput(entry, signal, tuple(shadows)))
    return tuple(inputs)


# ------------------------------------------------------------------------------------------------- the evaluation

def check_settings(settings: MemecoinSettings) -> None:
    """Refuse settings the evaluator cannot replicate (a latency outside (0, 300) s) before anything is opened."""
    _check_latency(settings)


def check_preregistered(settings: MemecoinSettings) -> None:
    """Refuse a configuration that is not the preregistered one: another seed or another frozen value is another test."""
    if settings.v2_null_seed != PREREGISTERED_SEED:
        raise ValueError(f"v2_null_seed must be the preregistered {PREREGISTERED_SEED}, not {settings.v2_null_seed}")
    defaults = MemecoinSettings()
    frozen = {**{name: getattr(defaults, name) for name in FROZEN_SETTINGS}, **FROZEN_OVERRIDES}
    changed = [f"{name} (must be {value})" for name, value in frozen.items() if getattr(settings, name) != value]
    if changed:
        raise ValueError(f"settings differ from the preregistered values: {', '.join(changed)}")


def code_commit() -> str | None:
    """The git commit of this code, with `-dirty` when its files changed, or None outside a git checkout."""
    here = Path(__file__).resolve().parent

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(here), *args], check=True, capture_output=True, text=True).stdout.strip()

    try:
        commit = git("rev-parse", "HEAD")
        root = git("rev-parse", "--show-toplevel")
        return commit + ("-dirty" if git("-C", root, "status", "--porcelain", "--", "src", "pyproject.toml") else "")
    except (OSError, subprocess.CalledProcessError):
        return None


class AccountingFault(RuntimeError):
    """The run's `no_trade` portfolio is not exactly its capital: its accounting cannot be trusted, nothing is evaluated."""


def _check_no_trade(database, run_id: str) -> None:
    connection = database.connection
    row = connection.execute("SELECT capital_sol, cash_sol, equity_sol FROM operator_portfolios WHERE run_id = ? AND "
                             "strategy = 'no_trade'", (run_id,)).fetchone()
    trades = connection.execute("SELECT COUNT(*) FROM operator_trades WHERE run_id = ? AND strategy = 'no_trade'",
                                (run_id,)).fetchone()[0]
    if row is None or trades or not Decimal(row[0]) == Decimal(row[1]) == Decimal(row[2]):
        raise AccountingFault(f"the no_trade portfolio of run {run_id} is missing or moved: the evaluation stops")


def _last_row_at(database) -> datetime | None:
    row = database.connection.execute("SELECT MAX(received_timestamp) FROM meme_snapshots").fetchone()
    return None if row[0] is None else datetime.fromisoformat(row[0])


def _find_run(database, run_id: str):
    """The run, or None when it is unknown or the copy has no operator tables (a backup taken before the operator)."""
    try:
        return OperatorStore(database).run(run_id)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return None


def run_evaluation(settings: MemecoinSettings, backup: Path, scratch: Path, options: EvalOptions) -> Evaluation:
    """Run the whole evaluation. Raises what `open_source` raises (`FileNotFoundError`, `SourceIsLive`), `ValueError`
    for a latency the evaluator cannot replicate, `RunNotFound` for an unknown `run_id` (or a copy without operator
    tables) and `SourceChanged` when the
    original changed while it ran."""
    check_settings(settings)
    opened = open_source(backup, scratch)
    series: SeriesStore | None = None
    try:
        if options.run_id is not None:                             # refuse before spending a pass on it
            if _find_run(opened.database, options.run_id) is None:
                raise RunNotFound(options.run_id)
            _check_no_trade(opened.database, options.run_id)
        result, series, hit = run_pass_a(settings, opened.database, Path(scratch), opened.original_sha256, options)
        by_policy = {name: evaluate_inputs(series, result.entries, eval_params(settings, options, policy))
                     for name, policy in POLICIES.items()}
        inputs = by_policy[MAIN_POLICY]
        reconciliation = None
        if options.run_id is not None:
            reconciliation = reconcile(result.entries, OperatorStore(opened.database), options.run_id,
                                       settings=settings, start=options.start, end=options.end)
        evaluation = Evaluation(
            options=options, settings_fingerprint=settings_fingerprint(settings), strategy_versions=strategy_versions(),
            source_sha256=opened.original_sha256, series_sha256=series.content_sha256(),
            first_snapshot_id=result.first_snapshot_id, last_snapshot_id=result.last_snapshot_id,
            series_rows=result.rows_added, late_rows=result.late_rows, cache_hit=hit, entries=result.entries,
            inputs=inputs, inputs_by_policy=by_policy, pairs=tuple(classify_pairs(inputs, end_at=options.end)),
            coverage=read_feed_coverage(opened.database), reconciliation=reconciliation,
            last_row_at=_last_row_at(opened.database),
        )
        opened.verify_unchanged()
        return evaluation
    finally:
        if series is not None:
            series.close()
        opened.close()
