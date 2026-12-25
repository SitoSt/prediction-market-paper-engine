"""Scratch series for the offline evaluator: the first in-universe row of each (pool, 5-minute slot).

Contract:
- the store lives in its own SQLite file (never the feed database); only rows whose mint was in the universe at
  their receipt instant are written, so a missing row means "no data in the universe" and nothing else;
- the first row added for a (pool, slot) wins (insertion order, like the live feed); later ones are dropped;
- `sol_usd` is the SOL/USD rate read when the event was consumed (it cannot be rebuilt later); `Decimal(0)` means
  "no valid rate then", not "absent";
- `content_sha256` hashes the rows ordered by (pool, slot) and never the file bytes, so it does not depend on
  how the writes were chunked into transactions or on the insertion order of distinct keys.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)
COLUMNS = "pool_address, slot, mint, snapshot_id, received_us, price_usd, liquidity_usd, sol_usd"


@dataclass(frozen=True)
class ObsRow:
    pool_address: str
    mint: str
    slot: int
    snapshot_id: int                  # insertion order of the source row
    received_at: datetime             # UTC, tz-aware
    price_usd: Decimal
    liquidity_usd: Decimal
    sol_usd: Decimal


def _micros(value: datetime) -> int:
    if value.tzinfo is None:
        raise ValueError("received_at must be timezone-aware")
    return (value.astimezone(UTC) - EPOCH) // MICROSECOND


def _row(values: sqlite3.Row | tuple) -> ObsRow:
    pool, slot, mint, snapshot_id, received_us, price, liquidity, sol_usd = values
    return ObsRow(pool, mint, slot, snapshot_id, EPOCH + received_us * MICROSECOND, Decimal(price), Decimal(liquidity),
                  Decimal(sol_usd))


class SeriesStore:
    """SQLite scratch file. `batch` rows per transaction (a write-speed knob that never changes the content)."""

    def __init__(self, path: Path, *, batch: int = 1000) -> None:
        self.path = Path(path)
        self._batch = max(1, batch)
        self._pending = 0
        self._connection = sqlite3.connect(self.path, isolation_level=None)
        self._connection.execute("PRAGMA synchronous = OFF")      # scratch data: rebuilt from the copy if lost
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS obs(
                   pool_address TEXT NOT NULL, slot INTEGER NOT NULL, mint TEXT NOT NULL, snapshot_id INTEGER NOT NULL,
                   received_us INTEGER NOT NULL, price_usd TEXT NOT NULL, liquidity_usd TEXT NOT NULL,
                   sol_usd TEXT NOT NULL, PRIMARY KEY (pool_address, slot)) WITHOUT ROWID""")

    def add(self, row: ObsRow) -> bool:
        """True when stored; False when the (pool, slot) already had a row (the first one wins)."""
        received_us = _micros(row.received_at)
        if self._pending == 0:
            self._connection.execute("BEGIN")
        cursor = self._connection.execute(
            f"INSERT OR IGNORE INTO obs({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (row.pool_address, row.slot, row.mint, row.snapshot_id, received_us, str(row.price_usd),
             str(row.liquidity_usd), str(row.sol_usd)))
        self._pending += 1
        if self._pending >= self._batch:
            self.flush()
        return cursor.rowcount == 1

    def flush(self) -> None:
        if self._pending:
            self._connection.execute("COMMIT")
            self._pending = 0

    def get(self, pool_address: str, slot: int) -> ObsRow | None:
        found = self._connection.execute(
            f"SELECT {COLUMNS} FROM obs WHERE pool_address = ? AND slot = ?", (pool_address, slot)).fetchone()
        return None if found is None else _row(found)

    def rows_after(self, pool_address: str, slot: int, *, until_slot: int | None = None) -> Iterator[ObsRow]:
        """Rows with `slot < row.slot` (and `<= until_slot` when given), ascending by slot."""
        limit = until_slot if until_slot is not None else 2**62
        cursor = self._connection.execute(
            f"SELECT {COLUMNS} FROM obs WHERE pool_address = ? AND slot > ? AND slot <= ? ORDER BY slot",
            (pool_address, slot, limit))
        for found in cursor:
            yield _row(found)

    def first_at_or_after(self, pool_address: str, at: datetime) -> ObsRow | None:
        """The lowest-slot row received at or after `at` (the entry row: decision + latency)."""
        found = self._connection.execute(
            f"SELECT {COLUMNS} FROM obs WHERE pool_address = ? AND received_us >= ? ORDER BY slot LIMIT 1",
            (pool_address, _micros(at))).fetchone()
        return None if found is None else _row(found)

    def pools(self) -> frozenset[str]:
        return frozenset(found[0] for found in self._connection.execute("SELECT DISTINCT pool_address FROM obs"))

    def content_sha256(self) -> str:
        digest = hashlib.sha256()
        for found in self._connection.execute(f"SELECT {COLUMNS} FROM obs ORDER BY pool_address, slot"):
            digest.update("|".join(str(value) for value in found).encode() + b"\n")
        return digest.hexdigest()

    def close(self) -> None:
        self.flush()
        self._connection.close()
