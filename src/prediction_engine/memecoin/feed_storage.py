"""Persistence for the operator-v2 feed: universe photos (compact rows + raw for passers), pins, watch state, coverage."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import NamedTuple

from prediction_engine.storage import Database

from .universe import Evaluation


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class PhotoRow(NamedTuple):
    photo_id: int
    taken_at: datetime
    tokens_seen: int
    tokens_passed: int


class FeedRepository:
    def __init__(self, database: Database):
        self.database = database

    def save_photo(self, taken_at: datetime, evaluations: list[Evaluation], raw_by_mint: dict[str, dict], rule: dict) -> int:
        connection = self.database.connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            cursor = connection.execute(
                "INSERT INTO universe_photos(taken_at, tokens_seen, tokens_passed, rule_json) VALUES (?, ?, ?, ?)",
                (_ts(taken_at), len(evaluations), sum(e.passed for e in evaluations), json.dumps(rule, sort_keys=True)),
            )
            photo_id = int(cursor.lastrowid)
            connection.executemany(
                """INSERT OR REPLACE INTO universe_evaluations(photo_id, mint, symbol, passed, reasons_json, age_days,
                   liquidity_usd, volume_24h_usd, holder_count, mint_disabled, freeze_disabled, tags_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(photo_id, e.mint, e.symbol, int(e.passed), json.dumps(list(e.reasons)), e.age_days, e.liquidity_usd,
                  e.volume_24h_usd, e.holder_count, None if e.mint_disabled is None else int(e.mint_disabled),
                  None if e.freeze_disabled is None else int(e.freeze_disabled), json.dumps(list(e.tags))) for e in evaluations],
            )
            connection.executemany(
                "INSERT OR REPLACE INTO universe_raw(photo_id, mint, raw_json) VALUES (?, ?, ?)",
                [(photo_id, mint, json.dumps(raw, separators=(",", ":"), sort_keys=True)) for mint, raw in raw_by_mint.items()],
            )
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        return photo_id

    def latest_photo(self) -> PhotoRow | None:
        row = self.database.connection.execute(
            "SELECT * FROM universe_photos ORDER BY taken_at DESC, photo_id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        return PhotoRow(row["photo_id"], datetime.fromisoformat(row["taken_at"]), row["tokens_seen"], row["tokens_passed"])

    def passed_mints(self, photo_id: int) -> list[str]:
        rows = self.database.connection.execute(
            "SELECT mint FROM universe_evaluations WHERE photo_id = ? AND passed = 1 ORDER BY mint", (photo_id,))
        return [row["mint"] for row in rows]
