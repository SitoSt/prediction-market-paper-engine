"""Persistence for the operator-v2 feed: universe photos (compact rows + raw for passers), pins, watch state, coverage."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import NamedTuple

from prediction_engine.storage import Database

from .secondary import SecondaryStatus
from .universe import Evaluation
from .verification import PoolWatch, VerifyState


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def is_collapse(passed: int, previous_passed: int | None) -> bool:
    """A photo that passed nobody, or fewer than half of the immediately preceding photo when that had >= 10 passers."""
    if passed == 0:
        return True
    return previous_passed is not None and previous_passed >= 10 and passed * 2 < previous_passed


class PhotoRow(NamedTuple):
    photo_id: int
    taken_at: datetime
    tokens_seen: int
    tokens_passed: int


class Pin(NamedTuple):
    mint: str
    network: str
    pool_address: str
    pinned_at: datetime
    photo_id: int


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

    def latest_accepted_photo(self) -> PhotoRow | None:
        """The newest photo that is not a collapse relative to its immediate predecessor; None if there is none."""
        rows = self.database.connection.execute("SELECT * FROM universe_photos ORDER BY taken_at, photo_id").fetchall()
        photos = [PhotoRow(r["photo_id"], datetime.fromisoformat(r["taken_at"]), r["tokens_seen"], r["tokens_passed"])
                  for r in rows]
        for index in range(len(photos) - 1, -1, -1):
            previous = photos[index - 1].tokens_passed if index > 0 else None
            if not is_collapse(photos[index].tokens_passed, previous):
                return photos[index]
        return None

    def passed_mints(self, photo_id: int) -> list[str]:
        rows = self.database.connection.execute(
            "SELECT mint FROM universe_evaluations WHERE photo_id = ? AND passed = 1 ORDER BY mint", (photo_id,))
        return [row["mint"] for row in rows]

    def pin(self, mint: str, network: str, pool_address: str, photo_id: int, pinned_at: datetime) -> None:
        """First pin wins: a mint that already has a pin keeps it."""
        self.database.connection.execute(
            "INSERT OR IGNORE INTO universe_pins(mint, network, pool_address, pinned_at, photo_id) VALUES (?, ?, ?, ?, ?)",
            (mint, network, pool_address, _ts(pinned_at), photo_id))

    def pins(self) -> dict[str, Pin]:
        rows = self.database.connection.execute("SELECT * FROM universe_pins ORDER BY mint")
        return {row["mint"]: Pin(row["mint"], row["network"], row["pool_address"],
                                 datetime.fromisoformat(row["pinned_at"]), row["photo_id"]) for row in rows}

    def add_pin_event(self, mint: str, observed_at: datetime, event: str, detail: dict) -> None:
        self.database.connection.execute(
            "INSERT INTO universe_pin_events(mint, observed_at, event, detail_json) VALUES (?, ?, ?, ?)",
            (mint, _ts(observed_at), event, json.dumps(detail, sort_keys=True)))

    def counter_get(self, month: str, provider: str) -> int:
        row = self.database.connection.execute(
            "SELECT calls FROM api_call_counter WHERE month = ? AND provider = ?", (month, provider)).fetchone()
        return int(row["calls"]) if row else 0

    def counter_add(self, month: str, provider: str, n: int = 1) -> None:
        self.database.connection.execute(
            """INSERT INTO api_call_counter(month, provider, calls) VALUES (?, ?, ?)
               ON CONFLICT(month, provider) DO UPDATE SET calls = calls + ?""", (month, provider, n, n))

    def save_watch(self, watch: PoolWatch) -> None:
        def opt(value: datetime | None) -> str | None:
            return None if value is None else _ts(value)

        self.database.connection.execute(
            """INSERT OR REPLACE INTO feed_watch_state(network, pool_address, mint, last_attempt, last_seen,
               consecutive_misses, verify_state, verify_started, dead_since, last_secondary, last_secondary_status,
               secondary_checks) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (watch.network, watch.pool_address, watch.mint, opt(watch.last_attempt), opt(watch.last_seen),
             watch.consecutive_misses, watch.state.value, opt(watch.verify_started), opt(watch.dead_since),
             opt(watch.last_secondary),
             None if watch.last_secondary_status is None else watch.last_secondary_status.value,
             watch.secondary_checks))

    def load_watches(self) -> dict[tuple[str, str], PoolWatch]:
        def opt(value: str | None) -> datetime | None:
            return None if value is None else datetime.fromisoformat(value)

        watches = {}
        for row in self.database.connection.execute("SELECT * FROM feed_watch_state ORDER BY network, pool_address"):
            status = row["last_secondary_status"]
            watches[(row["network"], row["pool_address"])] = PoolWatch(
                network=row["network"], pool_address=row["pool_address"], mint=row["mint"],
                last_attempt=opt(row["last_attempt"]), last_seen=opt(row["last_seen"]),
                consecutive_misses=row["consecutive_misses"], state=VerifyState(row["verify_state"]),
                verify_started=opt(row["verify_started"]), dead_since=opt(row["dead_since"]),
                last_secondary=opt(row["last_secondary"]),
                last_secondary_status=None if status is None else SecondaryStatus(status),
                secondary_checks=row["secondary_checks"])
        return watches

    def coverage_stored(self, day: date) -> bool:
        row = self.database.connection.execute("SELECT 1 FROM feed_coverage WHERE day = ?", (day.isoformat(),)).fetchone()
        return row is not None

    def latest_coverage_day(self) -> date | None:
        row = self.database.connection.execute("SELECT MAX(day) AS day FROM feed_coverage").fetchone()
        return date.fromisoformat(row["day"]) if row and row["day"] else None

    def save_coverage(self, day: date, expected: int, covered: int, pools: int, computed_at: datetime) -> None:
        """One row per UTC day, written once: a stored day is never overwritten."""
        self.database.connection.execute(
            "INSERT OR IGNORE INTO feed_coverage(day, expected, covered, pools, computed_at) VALUES (?, ?, ?, ?, ?)",
            (day.isoformat(), expected, covered, pools, _ts(computed_at)))

    def snapshot_times(self, network: str, pools: list[str], start: datetime, end: datetime,
                       source: str = "dexscreener") -> dict[tuple[str, str], list[datetime]]:
        """Raw-row receive times per pool in [start, end], ascending. Every requested pool has an entry."""
        times: dict[tuple[str, str], list[datetime]] = {(network, pool): [] for pool in pools}
        unique = sorted(set(pools))
        for offset in range(0, len(unique), 500):
            chunk = unique[offset:offset + 500]
            marks = ",".join("?" for _ in chunk)
            rows = self.database.connection.execute(
                f"""SELECT pool_address, received_timestamp FROM meme_snapshots
                    WHERE network = ? AND source = ? AND received_timestamp >= ? AND received_timestamp <= ?
                    AND pool_address IN ({marks}) ORDER BY received_timestamp, snapshot_id""",
                (network, source, _ts(start), _ts(end), *chunk))
            for row in rows:
                times[(network, row["pool_address"])].append(datetime.fromisoformat(row["received_timestamp"]))
        return times
