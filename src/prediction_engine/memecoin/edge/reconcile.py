"""Reconciliation of pass A with the signals an operator run persisted (spec section 11, task 14).

Contract:
- exact means: the set of `signal_id` of the evaluator equals the set of the run's breakout/dip signals in the range,
  and for every one `record_json == to_json(record)`; ALL signals are compared, including the ones the operator
  dropped for portfolio reasons (`risk_budget`, `halted`, `position_open`...): the evaluator does not model the
  portfolio, but it sees the same signal. Exits are never compared (they differ by design, spec section 10);
- version or settings drift against the run (different settings fingerprint, run started after `start`, run still
  open) only produces warnings: it does not change `exact`;
- pure: no clock and no writes; the caller owns the databases.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from prediction_engine.config import MemecoinSettings

from ..operator_storage import OperatorStore, to_json
from ..replay import settings_fingerprint
from .collect import SignalEntry

EVALUATED_STRATEGIES = ("breakout_24h", "dip_reversion")      # the null and no_trade engines have no evaluator arm


class RunNotFound(LookupError):
    """The run id is not in the operator tables: without it nothing can be reconciled (and nothing is 'exact')."""


@dataclass(frozen=True)
class JsonDifference:
    signal_id: str
    run_json: str
    evaluator_json: str


@dataclass(frozen=True)
class Reconciliation:
    run_id: str
    exact: bool
    n_run: int                                    # breakout/dip signals of the run inside the range
    n_evaluator: int
    n_matched: int                                # same signal_id and same record_json
    only_in_run: tuple[str, ...]                  # sorted signal ids
    only_in_evaluator: tuple[str, ...]
    json_differs: tuple[JsonDifference, ...]      # ordered by signal_id
    outcomes: tuple[tuple[str, int], ...]         # operator outcome of the matched signals, sorted (informative)
    warnings: tuple[str, ...]


def reconcile(entries: Sequence[SignalEntry], store: OperatorStore, run_id: str, *, settings: MemecoinSettings | None = None,
              start: datetime | None = None, end: datetime | None = None) -> Reconciliation:
    """Compare the evaluator's `entries` with `store.signals(run_id)` restricted to the evaluated strategies and,
    when given, to decided_at in [start, end). `settings` only enables the fingerprint warning."""
    run = store.run(run_id)
    if run is None:
        raise RunNotFound(run_id)
    rows = [row for row in store.signals(run_id) if row["strategy"] in EVALUATED_STRATEGIES]
    if start is not None or end is not None:
        rows = [row for row in rows if _inside(datetime.fromisoformat(row["decided_at"]), start, end)]
    on_run = {row["signal_id"]: row for row in rows}
    mine = {entry.record.signal_id: to_json(entry.record) for entry in entries}   # recomputed: never trust a stale copy
    only_run = tuple(sorted(set(on_run) - set(mine)))
    only_mine = tuple(sorted(set(mine) - set(on_run)))
    both = sorted(set(on_run) & set(mine))
    differs = tuple(JsonDifference(sid, on_run[sid]["record_json"], mine[sid])
                    for sid in both if on_run[sid]["record_json"] != mine[sid])
    different = {item.signal_id for item in differs}
    matched = [sid for sid in both if sid not in different]
    outcomes = tuple(sorted(Counter(on_run[sid]["outcome"] for sid in matched).items()))
    warnings: list[str] = []
    if settings is not None and settings_fingerprint(settings) != run.settings_fingerprint:
        warnings.append("settings_fingerprint differs from the run's: settings drifted since it was recorded")
    if start is not None and run.started_at > start:
        warnings.append("the run started after --from: earlier signals can only be on the evaluator side")
    if run.status == "running":
        warnings.append("the run is still marked running in this copy: its last signals may be missing")
    return Reconciliation(run_id, not (only_run or only_mine or differs), len(on_run), len(mine), len(matched),
                          only_run, only_mine, differs, outcomes, tuple(warnings))


def _inside(moment: datetime, start: datetime | None, end: datetime | None) -> bool:
    return (start is None or moment >= start) and (end is None or moment < end)

