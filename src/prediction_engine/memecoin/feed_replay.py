"""Rebuild from the recorded rows exactly what the live feed handed to its callbacks (plan C).

Live and replay must see the same observations in the same order, so this module copies the feed's emit filter:
- rows are read in INSERTION order (`snapshot_id`), which is the live arrival order even if the wall clock steps
  back (receipt times only select the range);
- a `dexscreener_request` row opens a batch (dexscreener rows before the first one in the range are skipped: live
  never emitted them in this range); inside a batch only requested addresses count, the first item per
  address wins, the SOL/USDC reference updates the rate BEFORE the batch's pools are emitted, unusable items and the
  reference itself are never emitted, and a pool whose base token is not its pinned mint is dropped;
- a batch that emitted at least one pool ends with a `BatchEndEvent` at its receipt time (live: `on_batch_end`),
  after its pools and before its state changes;
- a `watch_state` row (written by `Feed._notify` before its callback) is a verification-state change.
The universe at an instant comes from the stored photos in both modes (`UniverseHistory`).
"""

from __future__ import annotations

import json
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from prediction_engine.config import MemecoinSettings
from prediction_engine.storage import Database

from .feed import REQUEST_SOURCE, WATCH_STATE_SOURCE
from .feed_storage import FeedRepository, is_collapse
from .models import PoolSnapshot
from .normalize import DEX_SOURCE, parse_dexscreener_pair
from .verification import VerifyState
from .watch import PoolKey, SolUsdTracker

SOURCES = (REQUEST_SOURCE, DEX_SOURCE, WATCH_STATE_SOURCE)


@dataclass(frozen=True)
class SnapshotEvent:
    snapshot_id: int
    snapshot: PoolSnapshot


@dataclass(frozen=True)
class StateEvent:
    snapshot_id: int
    key: PoolKey
    state: VerifyState
    at: datetime


@dataclass(frozen=True)
class BatchEndEvent:
    """Every emitted pool of one DexScreener batch has been handed over (live: `Feed(on_batch_end=...)`)."""
    snapshot_id: int
    at: datetime


FeedEvent = SnapshotEvent | StateEvent | BatchEndEvent


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class FeedEventReader:
    """One pass over recorded rows. `sol_usd` follows the rows read so far, like `Feed.sol_usd` does live."""

    def __init__(self, database: Database, settings: MemecoinSettings):
        self._database = database
        self._reference = settings.reference_sol_pool
        self.sol_usd = SolUsdTracker(timedelta(seconds=settings.reference_max_age_seconds))
        self._mint_of = {(pin.network, pin.pool_address): pin.mint for pin in FeedRepository(database).pins().values()}

    def last_snapshot_id(self) -> int:
        row = self._database.connection.execute("SELECT COALESCE(MAX(snapshot_id), 0) FROM meme_snapshots").fetchone()
        return int(row[0])

    def events(self, *, after_id: int | None = None, before_id: int | None = None, start: datetime | None = None,
               end: datetime | None = None) -> Iterator[FeedEvent]:
        """Events with `after_id < snapshot_id < before_id` and `start <= received < end` (each bound optional)."""
        clauses, values = [f"source IN ({','.join('?' for _ in SOURCES)})"], list(SOURCES)
        for clause, value in (("snapshot_id > ?", after_id), ("snapshot_id < ?", before_id),
                              ("received_timestamp >= ?", None if start is None else _ts(start)),
                              ("received_timestamp < ?", None if end is None else _ts(end))):
            if value is not None:
                clauses.append(clause)
                values.append(value)
        rows = self._database.connection.execute(
            f"SELECT * FROM meme_snapshots WHERE {' AND '.join(clauses)} ORDER BY snapshot_id", values)
        requested: set[str] | None = None
        batch: list = []
        for row in rows:
            source = row["source"]
            if source == DEX_SOURCE:
                if requested is not None and row["pool_address"] in requested:     # no request row: never emitted
                    batch.append(row)
                continue
            yield from self._flush(batch)
            batch = []
            if source == REQUEST_SOURCE:
                requested = set(json.loads(row["raw_json"]).get("addresses", []))
            else:
                yield StateEvent(row["snapshot_id"], (row["network"], row["pool_address"]),
                                 VerifyState(json.loads(row["raw_json"])["state"]),
                                 datetime.fromisoformat(row["received_timestamp"]))
        yield from self._flush(batch)

    def _flush(self, batch: list) -> Iterator[SnapshotEvent | BatchEndEvent]:
        first: dict[str, tuple[int, PoolSnapshot | None]] = {}
        for row in batch:
            address = row["pool_address"]
            if address in first:
                continue
            received = datetime.fromisoformat(row["received_timestamp"])
            first[address] = (row["snapshot_id"], parse_dexscreener_pair(json.loads(row["raw_json"]), received))
        reference = first.get(self._reference)
        if reference is not None and reference[1] is not None:
            self.sol_usd.update(reference[1])             # the reference first: same-batch pools use this rate
        last: SnapshotEvent | None = None
        for address, (snapshot_id, snapshot) in first.items():
            if snapshot is None or address == self._reference:
                continue
            expected = self._mint_of.get((snapshot.network, address))
            if expected is not None and snapshot.token_address != expected:
                continue
            last = SnapshotEvent(snapshot_id, snapshot)
            yield last
        if last is not None:                              # like the live feed: only after at least one emitted pool
            yield BatchEndEvent(last.snapshot_id, last.snapshot.received_timestamp)


class UniverseHistory:
    """`(datetime) -> frozenset[str]`: the mints that pass in the latest ACCEPTED photo taken at or before that
    instant. A collapse (judged against the photo right before it, collapsed or not) is evidence, never a universe.
    The same source serves the live operator and the replay, so both see the same eligibility."""

    def __init__(self, database: Database):
        self._database = database
        self._repository = FeedRepository(database)
        self._count = -1
        self._times: list[datetime] = []
        self._mints: list[frozenset[str]] = []
        self._passed: dict[int, frozenset[str]] = {}

    def _refresh(self) -> None:
        count = self._database.connection.execute("SELECT COUNT(*) FROM universe_photos").fetchone()[0]
        if count == self._count:
            return
        rows = self._database.connection.execute(
            "SELECT photo_id, taken_at, tokens_passed FROM universe_photos ORDER BY taken_at, photo_id").fetchall()
        times, mints, previous = [], [], None
        for row in rows:
            if not is_collapse(row["tokens_passed"], previous):
                photo_id = row["photo_id"]
                if photo_id not in self._passed:
                    self._passed[photo_id] = frozenset(self._repository.passed_mints(photo_id))
                times.append(datetime.fromisoformat(row["taken_at"]))
                mints.append(self._passed[photo_id])
            previous = row["tokens_passed"]
        self._count, self._times, self._mints = count, times, mints

    def __call__(self, at: datetime) -> frozenset[str]:
        self._refresh()
        index = bisect_right(self._times, at) - 1
        return self._mints[index] if index >= 0 else frozenset()
