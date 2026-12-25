"""Pass A: the REAL breakout and dip strategies over the recorded rows, plus the in-universe series dump.

Contract:
- the strategies are the live classes fed exactly like `replay_range` feeds the operator: the same reader for the
  priming (from `preload_start(start)`) and for the range, so the SOL/USD tracker carries over; `price_sol` and
  therefore `to_json(record)` match what the operator persisted;
- per snapshot event the rate is read FROM THE READER AT ONCE (it is reader state and moves as the generator
  advances), the strategies run, and the row goes to the series only if its mint is in the universe at that instant;
- the shadows of a signal at slot s are chosen DEFERRED: just before the first snapshot event with slot >= s+1 is
  given to anything (the strategies' grids still retain the anchor s-300 and hold every candidate's row of slot s),
  or at the end of the range. A row that arrives after its slot was resolved is counted in `late_rows`;
- signals come out ordered by (decided_at, signal_id), the order of `OperatorStore.signals`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from prediction_engine.config import MemecoinSettings
from prediction_engine.storage import Database

from ..feed_replay import FeedEventReader, SnapshotEvent, UniverseHistory
from ..operator_storage import to_json
from ..slots import SlotGrid, preload_start, slot_of, slot_start
from ..strategies_v2 import Breakout24h, DipReversion, SignalRecord, SlotStrategy
from .series import ObsRow, SeriesStore
from .shadows import ShadowPick, Status, pick_shadows


@dataclass(frozen=True)
class SignalEntry:
    """A real signal ready to evaluate, with its shadows already chosen."""
    record: SignalRecord                          # signal_id == f"{strategy}|{mint}|{slot}"
    record_json: str                              # to_json(record): what the operator stores in `record_json`
    day: date                                     # UTC day of slot_start(record.slot): the bootstrap block
    status: Status
    shadows: tuple[ShadowPick, ...]               # up to K picks when "ok", empty if thin_universe
    n_candidates: int


@dataclass(frozen=True)
class CollectResult:
    entries: tuple[SignalEntry, ...]
    rows_added: int                               # series rows written (first row per pool and slot, in universe)
    first_snapshot_id: int | None                 # snapshot ids of the first and last event read in the range
    last_snapshot_id: int | None
    late_rows: int                                # in-universe rows that arrived after their slot was resolved


def _entry(record: SignalRecord, status: Status, shadows: tuple[ShadowPick, ...], n_candidates: int) -> SignalEntry:
    return SignalEntry(record, to_json(record), slot_start(record.slot).date(), status, shadows, n_candidates)


def collect(settings: MemecoinSettings, source: Database, series: SeriesStore, *, start: datetime, end: datetime,
            seed: int, k: int = 20, min_candidates: int = 10) -> CollectResult:
    """Signals with their shadows (`seed`, `k`, `min_candidates`: see `pick_shadows`) and the series dump."""
    reader = FeedEventReader(source, settings)
    universe = UniverseHistory(source)
    strategies: list[SlotStrategy] = [Breakout24h(universe=universe, sol_usd=reader.sol_usd),
                                      DipReversion(universe=universe, sol_usd=reader.sol_usd)]
    for event in reader.events(start=preload_start(start), end=start):
        if isinstance(event, SnapshotEvent):
            for strategy in strategies:
                strategy.prime([event.snapshot])
    grids: dict[str, SlotGrid] = {strategy.name: strategy.grid for strategy in strategies}
    pending: list[SignalRecord] = []
    entries: list[SignalEntry] = []
    rows_added, late_rows, resolved_through = 0, 0, None
    first_id, last_id = None, None

    def resolve(before_slot: int | None) -> None:
        """Choose the shadows of every pending signal with slot < `before_slot` (all of them when None)."""
        nonlocal pending, resolved_through
        ready = [r for r in pending if before_slot is None or r.slot < before_slot]
        pending = [r for r in pending if r not in ready]
        for record in ready:
            status, picks, n_candidates = pick_shadows(seed, record, universe(record.decided_at), grids[record.strategy],
                                                       k=k, min_candidates=min_candidates)
            entries.append(_entry(record, status, picks, n_candidates))
            resolved_through = record.slot if resolved_through is None else max(resolved_through, record.slot)

    for event in reader.events(start=start, end=end):
        if not isinstance(event, SnapshotEvent):
            continue
        snapshot = event.snapshot
        slot = slot_of(snapshot.received_timestamp)
        resolve(slot)                                         # before anything observes this event
        first_id = event.snapshot_id if first_id is None else first_id
        last_id = event.snapshot_id
        rate = reader.sol_usd(snapshot)                       # reader state: read it before the generator moves on
        for strategy in strategies:
            strategy.on_snapshot(snapshot, [])
            pending.extend(strategy.drain_signals())
        mint = snapshot.token_address
        if mint is not None and mint in universe(snapshot.received_timestamp):
            rows_added += series.add(ObsRow(snapshot.pool_address, mint, slot, event.snapshot_id,
                                            snapshot.received_timestamp, snapshot.price_usd, snapshot.liquidity_usd,
                                            rate))
            if resolved_through is not None and slot <= resolved_through:
                late_rows += 1
    resolve(None)
    series.flush()
    entries.sort(key=lambda entry: (entry.record.decided_at, entry.record.signal_id))
    return CollectResult(tuple(entries), rows_added, first_id, last_id, late_rows)
