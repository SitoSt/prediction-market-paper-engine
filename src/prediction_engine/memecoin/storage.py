"""Persistence for raw pool snapshots and simulated trades."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import NamedTuple

from prediction_engine.storage import Database

from .models import MemeTrade


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class StoredSnapshot(NamedTuple):
    snapshot_id: int
    network: str
    pool_address: str
    source: str
    received: datetime
    raw: dict


def _stored(row) -> StoredSnapshot:
    return StoredSnapshot(
        snapshot_id=row["snapshot_id"], network=row["network"], pool_address=row["pool_address"],
        source=row["source"], received=datetime.fromisoformat(row["received_timestamp"]),
        raw=json.loads(row["raw_json"]),
    )


class SnapshotRepository:
    """Append-only raw pool items. Replay order: receipt time, then insertion id."""

    def __init__(self, database: Database):
        self.database = database
        self.corrupt_rows = 0           # rows skipped by iter_range because they could not be decoded

    def append(self, network: str, pool_address: str, source: str, received: datetime, raw: dict) -> int:
        cursor = self.database.connection.execute(
            """INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json)
               VALUES (?, ?, ?, ?, ?)""",
            (network, pool_address, source, _timestamp(received), json.dumps(raw, separators=(",", ":"), sort_keys=True)),
        )
        return int(cursor.lastrowid)

    def iter_range(self, start: datetime, end: datetime, source: str | None = None) -> Iterator[StoredSnapshot]:
        clause, extra = ("AND source = ?", (source,)) if source is not None else ("", ())
        rows = self.database.connection.execute(
            f"""SELECT * FROM meme_snapshots WHERE received_timestamp >= ? AND received_timestamp <= ? {clause}
               ORDER BY received_timestamp, snapshot_id""",
            (_timestamp(start), _timestamp(end), *extra),
        )
        for row in rows:
            try:
                yield _stored(row)
            except (ValueError, TypeError):
                self.corrupt_rows += 1

    def for_pool(self, network: str, pool_address: str) -> list[StoredSnapshot]:
        rows = self.database.connection.execute(
            """SELECT * FROM meme_snapshots WHERE network = ? AND pool_address = ?
               ORDER BY received_timestamp, snapshot_id""",
            (network, pool_address),
        )
        return [_stored(row) for row in rows]


class TradeRepository:
    def __init__(self, database: Database):
        self.database = database

    def record(self, run_id: str, trade: MemeTrade) -> None:
        self.database.connection.execute(
            "INSERT INTO meme_trades(run_id, trade_id, trade_json) VALUES (?, ?, ?)",
            (run_id, trade.trade_id, trade.model_dump_json()),
        )

    def list(self, run_id: str) -> list[MemeTrade]:
        rows = self.database.connection.execute(
            "SELECT trade_json FROM meme_trades WHERE run_id = ? ORDER BY row_id", (run_id,)
        )
        return [MemeTrade.model_validate_json(row["trade_json"]) for row in rows]
