"""Start, resume and replay operator runs. One code path: a restart IS a replay of the run's own rows.

A run is anchored to `first_snapshot_id` (the first raw row it owns). Its strategies are primed with the emitted
snapshots received from `preload_start(started_at)` up to that row, then every event from that row on is processed
in insertion order. A resume does exactly that on the live database before handing over to the feed; the store
refuses any rewritten row that differs (`ReplayDivergence`), and a changed settings fingerprint is refused up front.
No path calls `engine.finish()`: stopping writes nothing that a continuous run would not write.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from prediction_engine.config import MemecoinSettings
from prediction_engine.storage import Database

from .feed_replay import FeedEventReader, SnapshotEvent, UniverseHistory
from .operator import Operator
from .operator_storage import OperatorStore
from .replay import settings_fingerprint
from .slots import preload_start
from .strategies_v2 import UniverseSource, V2Strategy
from .watch import SolUsdTracker

StrategyFactory = Callable[[UniverseSource, SolUsdTracker], dict[str, V2Strategy]]


def new_run_id(settings: MemecoinSettings, now: datetime) -> str:
    return f"operator-{now:%Y%m%dT%H%M%S}-{settings_fingerprint(settings)[:8]}"


def _operator(settings, store, run_id, reader, source, make_strategies, clock) -> Operator:
    universe = UniverseHistory(source)
    strategies = make_strategies(universe, reader.sol_usd) if make_strategies is not None else None
    return Operator(settings, store, run_id=run_id, sol_usd=reader.sol_usd, universe=universe, strategies=strategies,
                    clock=clock)


def _prime(operator: Operator, reader: FeedEventReader, started_at: datetime, first_snapshot_id: int) -> None:
    events = reader.events(start=preload_start(started_at), before_id=first_snapshot_id)
    operator.prime(event.snapshot for event in events if isinstance(event, SnapshotEvent))


def _drive(operator: Operator, events) -> int:
    count = 0
    for event in events:
        if isinstance(event, SnapshotEvent):
            operator.on_snapshot(event.snapshot, write_state=False)
        else:
            operator.on_verification(event.key, event.state, event.at, write_state=False)
        count += 1
    operator.flush()
    return count


def start_run(settings: MemecoinSettings, database: Database, *, now: datetime, run_id: str | None = None,
              make_strategies: StrategyFactory | None = None, clock=None) -> Operator:
    """A new run that owns every raw row written from now on."""
    store, reader = OperatorStore(database), FeedEventReader(database, settings)
    run_id = run_id or new_run_id(settings, now)
    first = reader.last_snapshot_id() + 1
    operator = _operator(settings, store, run_id, reader, database, make_strategies, clock)   # fails without a seed
    with store.transaction():
        store.begin_run(run_id, now, first, settings_fingerprint(settings), tuple(operator.engines))
    _prime(operator, reader, now, first)
    with store.transaction():
        operator.write_state(now)                        # every portfolio starts visible at its capital
    return operator


def resume_run(settings: MemecoinSettings, database: Database, *, run_id: str,
               make_strategies: StrategyFactory | None = None, clock=None) -> Operator:
    """Rebuild a recorded run from its own rows (same code as `replay_run`), ready to continue live."""
    store, reader = OperatorStore(database), FeedEventReader(database, settings)
    run = store.run(run_id)
    if run is None:
        raise ValueError(f"unknown operator run: {run_id!r}")
    if run.settings_fingerprint != settings_fingerprint(settings):
        raise ValueError("settings changed since the run started: start a new run instead of resuming")
    operator = _operator(settings, store, run_id, reader, database, make_strategies, clock)
    if tuple(operator.engines) != run.strategies:
        raise ValueError("the strategy set changed since the run started: start a new run instead of resuming")
    _prime(operator, reader, run.started_at, run.first_snapshot_id)
    _drive(operator, reader.events(after_id=run.first_snapshot_id - 1))
    with store.transaction():
        store.mark_running(run_id)
    return operator


def replay_run(settings: MemecoinSettings, source: Database, target: Database, *, run_id: str,
               make_strategies: StrategyFactory | None = None) -> Operator:
    """Re-run a recorded run from the source rows into a fresh target database (audit and the equivalence test)."""
    run = OperatorStore(source).run(run_id)
    if run is None:
        raise ValueError(f"unknown operator run: {run_id!r}")
    store, reader = OperatorStore(target), FeedEventReader(source, settings)
    operator = _operator(settings, store, run_id, reader, source, make_strategies, None)
    with store.transaction():
        store.begin_run(run_id, run.started_at, run.first_snapshot_id, settings_fingerprint(settings),
                        tuple(operator.engines))
    _prime(operator, reader, run.started_at, run.first_snapshot_id)
    _drive(operator, reader.events(after_id=run.first_snapshot_id - 1))
    with store.transaction():
        store.close_run(run_id, operator.last_event_at or run.started_at, "replayed", "replay_complete")
    return operator


def replay_range(settings: MemecoinSettings, source: Database, target: Database, *, run_id: str, start: datetime,
                 end: datetime, make_strategies: StrategyFactory | None = None) -> Operator:
    """Replay any receipt-time range [start, end) of recorded rows, primed from `preload_start(start)`."""
    store, reader = OperatorStore(target), FeedEventReader(source, settings)
    operator = _operator(settings, store, run_id, reader, source, make_strategies, None)
    with store.transaction():
        store.begin_run(run_id, start, 0, settings_fingerprint(settings), tuple(operator.engines))
    history = reader.events(start=preload_start(start), end=start)
    operator.prime(event.snapshot for event in history if isinstance(event, SnapshotEvent))
    _drive(operator, reader.events(start=start, end=end))
    with store.transaction():
        store.close_run(run_id, operator.last_event_at or start, "replayed", "replay_complete")
    return operator
