"""Builders for the plan D tests: a synthetic feed database written row by row (no feed, no providers)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from memecoin_helpers import NOW, dex_item
from test_feed_storage import ev

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.feed import REQUEST_SOURCE
from prediction_engine.memecoin.feed_storage import FeedRepository
from prediction_engine.memecoin.normalize import DEX_SOURCE
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.memecoin.watch import WSOL
from prediction_engine.storage import Database

REF = MemecoinSettings().reference_sol_pool
Value = str | Decimal | None


@dataclass(frozen=True)
class WrittenSeries:
    request_ids: Mapping[int, int]      # slot offset k -> snapshot_id of that batch's request row
    pool_rows: int                      # pool rows written (None prices write nothing)


def write_series(db: Database, pools: Mapping[str, str], slots: Iterable[int], *,
                 price: Callable[[str, int], Value] = lambda pool, k: "1.00",
                 liquidity: Callable[[str, int], Value] = lambda pool, k: "100000",
                 rate: str | None | Callable[[int], str | None] = "150",
                 universe: Callable[[int], Iterable[str]] | None = None,
                 offset: float = 1.0) -> WrittenSeries:
    """Write, for each slot offset `k` of `slots` (IN THE ORDER GIVEN: that is the insertion order), one batch:
    a `dexscreener_request` row at NOW + 300 k + offset listing REF and every pool, then (all at +0.5 s after the
    request) the REF row (SOL/USD = `rate`, `None` = no reference row) and one pool row per pool in the order of
    `pools` (pool address -> mint). `price(pool, k)` / `liquidity(pool, k)` return a decimal string; a `None`
    price leaves that pool out of the batch (a gap), a `None` liquidity is not allowed.
    Slot `k` starts at NOW + 300 k, so the absolute slot is `slot_of(NOW) + k` (tests/slot_helpers.BASE + k).
    `pools` are pinned to their mints; `universe(k)` gives the mints of the universe photo taken at the START of
    slot k (a photo is saved only when the set changes; it must not be empty or it is a "collapse" and is
    ignored); default: every mint of `pools` from the first slot on."""
    slots = list(slots)
    repository, rows = FeedRepository(db), SnapshotRepository(db)
    mints = list(dict.fromkeys(pools.values()))
    previous: frozenset[str] | None = None
    photo_id = 1
    for k in sorted(set(slots)):
        current = frozenset(mints if universe is None else universe(k))
        if current != previous and (universe is not None or previous is None):
            photo_id = repository.save_photo(NOW + timedelta(seconds=300 * k), [ev(m, True) for m in sorted(current)],
                                             {}, {})
            previous = current
    for pool, mint in pools.items():
        repository.pin(mint, "solana", pool, photo_id, NOW)
    request_ids: dict[int, int] = {}
    pool_rows = 0
    db.connection.execute("BEGIN IMMEDIATE")
    try:
        for k in slots:
            at = NOW + timedelta(seconds=300 * k + offset)
            seen = at + timedelta(seconds=0.5)
            request_ids[k] = rows.append("solana", "batch", REQUEST_SOURCE, at, {"addresses": [REF, *pools]})
            value = rate(k) if callable(rate) else rate
            if value is not None:
                rows.append("solana", REF, DEX_SOURCE, seen, dex_item(REF, base=WSOL, price=value))
            for pool, mint in pools.items():
                p = price(pool, k)
                if p is None:
                    continue
                rows.append("solana", pool, DEX_SOURCE, seen,
                            dex_item(pool, base=mint, price=str(p), liquidity=float(liquidity(pool, k))))
                pool_rows += 1
        db.connection.execute("COMMIT")
    except BaseException:
        db.connection.execute("ROLLBACK")
        raise
    return WrittenSeries(request_ids, pool_rows)
