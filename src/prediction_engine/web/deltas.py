"""Turn rows recorded in SQLite into wire messages: a bounded snapshot first, then only what changed.

Append-only tables advance a rowid watermark. Tables the engine updates in place (portfolio, positions,
runs) are re-read on every poll and diffed, because a watermark or `updated_at` would silently miss an
edit. `pipeline_event` messages are inferred from the timestamps already recorded in each table; the web
package does not instrument the engine.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from prediction_engine.memecoin.normalize import parse_snapshot

from .messages import InvalidWireValue, Message, Mode, decimal_text, parse_timestamp
from .readers import open_readonly, table_names

LOGGER = logging.getLogger("prediction_engine.web")

RETRY_FIRST_SECONDS = 1
RETRY_MAX_SECONDS = 30

STAGES = ("sources", "book", "strategy", "risk", "execution", "ledger")

# Rows the operator's feed writes into meme_snapshots that are bookkeeping, not pool observations.
FEED_CONTROL_SOURCES = frozenset({"dexscreener_request", "verification", "watch_state"})
NAME_MISS_RETRY_SECONDS = 30

Builder = Callable[..., dict[str, Any]]  # (row) or, for specs with `names=True`, (row, names)
When = Callable[[sqlite3.Row], str | None]


class NotAnAsset(ValueError):
    """A snapshot row that is feed bookkeeping: it only pulses the pipeline and is not counted as skipped."""


class PoolNames:
    """Readable names for pool addresses, taken from the latest recorded snapshot of each pool."""

    def __init__(self, connection: sqlite3.Connection, clock: Callable[[], datetime]):
        self._connection = connection
        self._clock = clock
        self._hits: dict[str, str] = {}
        self._misses: dict[str, datetime] = {}

    def label(self, pool_address: str) -> str:
        """The pool's name, or its address when no snapshot names it yet (retried every 30 s)."""
        if pool_address in self._hits:
            return self._hits[pool_address]
        now = self._clock()
        missed = self._misses.get(pool_address)
        if missed is not None and now - missed < timedelta(seconds=NAME_MISS_RETRY_SECONDS):
            return pool_address
        name = self._lookup(pool_address)
        if name is None:
            self._misses[pool_address] = now
            return pool_address
        self._misses.pop(pool_address, None)
        self._hits[pool_address] = name
        return name

    def _lookup(self, pool_address: str) -> str | None:
        try:
            row = self._connection.execute(
                "SELECT source, raw_json, received_timestamp FROM meme_snapshots WHERE network = 'solana' "
                "AND pool_address = ? AND source NOT IN ('dexscreener_request', 'verification', 'watch_state') "
                "ORDER BY received_timestamp DESC, snapshot_id DESC LIMIT 1", (pool_address,),
            ).fetchone()
            if row is None:
                return None
            snapshot = parse_snapshot(row["source"], json.loads(row["raw_json"]), "solana", parse_timestamp(row["received_timestamp"]))
        except (sqlite3.Error, ValueError, TypeError):
            return None
        return snapshot.name if snapshot is not None and snapshot.name else None


def fields(*names: str, money: tuple[str, ...] = (), flags: tuple[str, ...] = ()) -> Builder:
    """Pick the named columns that exist in the row; money is validated as decimal text, flags become booleans."""

    def build(row: sqlite3.Row) -> dict[str, Any]:
        columns = row.keys()
        data: dict[str, Any] = {}
        for name in names:
            if name not in columns:
                continue
            value = row[name]
            if name in money and value is not None:
                value = decimal_text(value)
            elif name in flags:
                value = bool(value)
            data[name] = value
        return data

    return build


def _column(name: str) -> When:
    return lambda row: row[name]


def build_asset_tick(row: sqlite3.Row) -> dict[str, Any]:
    if row["source"] in FEED_CONTROL_SOURCES:
        raise NotAnAsset(row["source"])
    snapshot = parse_snapshot(
        row["source"], json.loads(row["raw_json"]), row["network"], parse_timestamp(row["received_timestamp"]),
    )
    if snapshot is None:
        raise InvalidWireValue(f"unusable snapshot {row['snapshot_id']}")
    return {
        "network": snapshot.network,
        "pool_address": snapshot.pool_address,
        "name": snapshot.name,
        "price_usd": decimal_text(snapshot.price_usd),
        "liquidity_usd": decimal_text(snapshot.liquidity_usd),
        "fdv_usd": None if snapshot.fdv_usd is None else decimal_text(snapshot.fdv_usd),
        "pool_created_at": snapshot.pool_created_at.isoformat(),
        "source": snapshot.source,
    }


def _trade_data(run_id: str, trade: dict[str, Any], **extra: Any) -> dict[str, Any]:
    price = trade.get("price_usd")
    return {
        "run_id": run_id,
        "trade_id": trade["trade_id"],
        "pool_address": trade["pool_address"],
        "side": trade["side"],
        "status": trade["status"],
        "reason": trade.get("reason"),
        "quantity": decimal_text(trade["quantity"]),
        "usd_amount": decimal_text(trade["usd_amount"]),
        "price_usd": None if price is None else decimal_text(price),
        "fee_usd": decimal_text(trade.get("fee_usd", "0")),
        "executed_at": trade["executed_at"],
        **extra,
    }


def build_meme_trade(row: sqlite3.Row) -> dict[str, Any]:
    return _trade_data(row["run_id"], json.loads(row["trade_json"]))


def build_operator_trade(row: sqlite3.Row, names: PoolNames) -> dict[str, Any]:
    trade = json.loads(row["trade_json"])
    return _trade_data(
        portfolio_id(row), trade, market_id=names.label(trade["pool_address"]), strategy=row["strategy"],
    )


def build_operator_signal(row: sqlite3.Row, names: PoolNames) -> dict[str, Any]:
    """A signal is shown as accepted when the engine queued it. A rejection the engine reports later (the row is
    updated in place) is not seen: append-only reading only learns the outcome recorded at the time of the signal."""
    queued = row["outcome"] in ("queued", "filled")
    record = json.loads(row["record_json"])
    return {
        "run_id": portfolio_id(row), "intent_id": row["signal_id"], "market_id": names.label(row["pool_address"]),
        "allowed": queued, "reason_code": None if queued else row["outcome"], "tripped_by": None, "blocked_by": None,
        "detail": record.get("reason"), "evaluated_at": row["decided_at"], "strategy": row["strategy"],
    }


def _operator_trade_time(row: sqlite3.Row) -> str:
    return json.loads(row["trade_json"])["executed_at"]


def portfolio_id(row: sqlite3.Row) -> str:
    """The operator keeps one portfolio per strategy inside a run; the dashboard keys portfolios by this id."""
    return f"{row['run_id']}/{row['strategy']}"


def build_operator_portfolio(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "run_id": portfolio_id(row), "strategy": row["strategy"], "unit": "SOL",
        "cash": decimal_text(row["cash_sol"]), "reserved": decimal_text(row["locked_sol"]),
        "equity": decimal_text(row["equity_sol"]), "capital": decimal_text(row["capital_sol"]),
        "halted": bool(row["halted"]), "updated_at": row["updated_at"],
    }


def build_operator_run_health(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "scope": "run", "run_id": portfolio_id(row), "strategy": row["strategy"], "status": row["status"],
        "stop_reason": row["stop_reason"], "started_at": row["started_at"], "ended_at": row["stopped_at"],
        "bankroll": decimal_text(row["capital_sol"]),
    }


def build_operator_position(row: sqlite3.Row, names: PoolNames) -> dict[str, Any]:
    """Quantity and entry price only: the operator tracks no cost basis or mark in this table, and none is invented."""
    return {
        "run_id": portfolio_id(row), "market_id": names.label(row["pool_address"]), "token_id": row["position_id"],
        "outcome": "long", "quantity": decimal_text(row["quantity"]), "cost_basis": None, "realized_pnl": None,
        "entry_price_usd": decimal_text(row["entry_price_usd"]), "opened_at": row["opened_at"], "exposed": True,
        "exit_pending": bool(row["exit_pending"]), "stuck": bool(row["stuck"]), "verify_state": row["verify_state"],
    }


def closed_operator_position(last: dict[str, Any], names: PoolNames) -> dict[str, Any]:
    """The operator deletes a position's row when it closes; the browser is told it is flat."""
    return {
        "run_id": f"{last['run_id']}/{last['strategy']}", "market_id": names.label(last["pool_address"]),
        "token_id": last["position_id"], "outcome": "long", "quantity": "0", "cost_basis": None,
        "realized_pnl": None, "exposed": False,
    }


def _meme_trade_time(row: sqlite3.Row) -> str:
    return json.loads(row["trade_json"])["executed_at"]


def _run_health(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "scope": "run",
        "run_id": row["run_id"],
        "strategy": row["strategy"],
        "status": row["status"],
        "stop_reason": row["stop_reason"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "bankroll": decimal_text(row["bankroll"]),
    }


def _api_calls(row: sqlite3.Row) -> dict[str, Any]:
    return {"scope": "api_calls", "month": row["month"], "provider": row["provider"], "calls": int(row["calls"])}


@dataclass(frozen=True)
class AppendSource:
    """A table that only ever receives new rows. `kind` None means the row only produces a pipeline pulse."""

    table: str
    stage: str
    when: When
    columns: str = "*"
    kind: str | None = None
    build: Builder | None = None
    names: bool = False


@dataclass(frozen=True)
class MutableSource:
    """A small table the engine updates in place; it is re-read and diffed on every poll."""

    table: str
    key: tuple[str, ...]
    kind: str
    build: Builder
    when: When
    query: str | None = None
    names: bool = False
    requires: tuple[str, ...] = ()
    gone: Callable[[dict[str, Any], PoolNames], dict[str, Any]] | None = None  # built for a key whose row vanished


APPEND_SOURCES: tuple[AppendSource, ...] = (
    AppendSource("raw_events", "sources", _column("received_timestamp"), columns="received_timestamp"),
    AppendSource("reference_prices", "sources", _column("received_timestamp"), columns="received_timestamp"),
    AppendSource(
        "meme_snapshots", "sources", _column("received_timestamp"), kind="asset_tick", build=build_asset_tick,
    ),
    AppendSource("book_snapshots", "book", _column("received_timestamp"), columns="received_timestamp"),
    AppendSource("book_deltas", "book", _column("received_timestamp"), columns="received_timestamp"),
    AppendSource("opportunities", "strategy", _column("observed_at"), columns="observed_at"),
    AppendSource("intents", "strategy", _column("decision_at"), columns="decision_at"),
    AppendSource("meme_judgments", "strategy", _column("computed_at"), columns="computed_at"),
    AppendSource(
        "risk_decisions", "risk", _column("evaluated_at"), kind="decision",
        build=fields(
            "run_id", "intent_id", "market_id", "allowed", "reason_code", "tripped_by", "blocked_by", "detail",
            "evaluated_at", flags=("allowed",),
        ),
    ),
    AppendSource(
        "fills", "execution", _column("filled_at"), kind="fill",
        build=fields(
            "run_id", "fill_id", "intent_id", "market_id", "token_id", "filled_at", "quantity", "price", "fee",
            money=("quantity", "price", "fee"),
        ),
    ),
    AppendSource("meme_trades", "execution", _meme_trade_time, kind="fill", build=build_meme_trade),
    AppendSource("operator_signals", "strategy", _column("decided_at"), kind="decision", build=build_operator_signal, names=True),
    AppendSource(
        "operator_trades", "execution", _operator_trade_time, kind="fill", build=build_operator_trade, names=True,
    ),
)

MUTABLE_SOURCES: tuple[MutableSource, ...] = (
    MutableSource(
        "portfolio", ("run_id",), "portfolio",
        fields("run_id", "cash", "reserved", "eur_per_quote", "conversion_at", "updated_at",
               money=("cash", "reserved", "eur_per_quote")),
        _column("updated_at"),
    ),
    MutableSource(
        "positions", ("run_id", "market_id", "token_id"), "position",
        fields("run_id", "market_id", "token_id", "outcome", "quantity", "cost_basis", "realized_pnl", "updated_at",
               "exposed", "potential_loss", "mark_price", "marked_at",
               money=("quantity", "cost_basis", "realized_pnl", "potential_loss", "mark_price"), flags=("exposed",)),
        _column("updated_at"),
    ),
    MutableSource(
        "runs", ("run_id",), "health", _run_health, lambda row: row["ended_at"] or row["started_at"],
        query="SELECT * FROM runs ORDER BY started_at DESC LIMIT 20",
    ),
    MutableSource(
        "api_call_counter", ("month", "provider"), "health", _api_calls, lambda row: None,
    ),
    MutableSource(
        "operator_portfolios", ("run_id", "strategy"), "portfolio", build_operator_portfolio, _column("updated_at"),
    ),
    MutableSource(
        "operator_portfolios", ("run_id", "strategy"), "health", build_operator_run_health,
        lambda row: row["stopped_at"] or row["started_at"], requires=("operator_runs",),
        query="SELECT p.run_id, p.strategy, p.capital_sol, r.status, r.stop_reason, r.started_at, r.stopped_at "
              "FROM operator_portfolios p LEFT JOIN operator_runs r ON r.run_id = p.run_id",
    ),
    MutableSource(
        "operator_positions", ("run_id", "strategy", "position_id"), "position", build_operator_position,
        lambda row: None, names=True, gone=closed_operator_position,
    ),
)

ALL_TABLES = frozenset(spec.table for spec in APPEND_SOURCES) | frozenset(spec.table for spec in MUTABLE_SOURCES)


class DeltaTracker:
    """Reads one open read-only database: `snapshot()` once, then `poll()` for what is new or changed."""

    def __init__(
        self, connection: sqlite3.Connection, *, source: str, mode: Mode = "live", snapshot_rows: int = 200,
        batch_rows: int = 500, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._connection = connection
        self._source = source
        self._mode = mode
        self._snapshot_rows = snapshot_rows
        self._batch_rows = batch_rows
        self._clock = clock
        self._watermarks: dict[str, int] = {}
        self._seen: dict[str, dict[tuple, tuple]] = {}
        self._last_rows: dict[str, dict[tuple, dict[str, Any]]] = {}
        self._names = PoolNames(connection, clock)
        self._present: set[str] = set()
        self._latest: datetime | None = None
        self.skipped = 0

    def snapshot(self) -> list[Message]:
        self._present = table_names(self._connection)
        messages: list[Message] = []
        for spec in APPEND_SOURCES:
            if spec.table not in self._present:
                continue
            rows = self._connection.execute(
                f"SELECT rowid AS _rowid, {spec.columns} FROM {spec.table} ORDER BY rowid DESC LIMIT ?",
                (self._snapshot_rows,),
            ).fetchall()
            rows.reverse()
            self._watermarks[spec.table] = rows[-1]["_rowid"] if rows else 0
            for row in rows:
                messages.extend(self._row_messages(spec, row, pulse=False))
        messages.extend(self._mutable_changes())
        return messages

    def poll(self) -> list[Message]:
        self._present = table_names(self._connection)
        messages: list[Message] = []
        for spec in APPEND_SOURCES:
            if spec.table not in self._present:
                continue
            mark = self._watermarks.setdefault(spec.table, 0)
            rows = self._connection.execute(
                f"SELECT rowid AS _rowid, {spec.columns} FROM {spec.table} WHERE rowid > ? ORDER BY rowid LIMIT ?",
                (mark, self._batch_rows),
            ).fetchall()
            if rows:
                self._watermarks[spec.table] = rows[-1]["_rowid"]
            for row in rows:
                messages.extend(self._row_messages(spec, row, pulse=True))
        messages.extend(self._mutable_changes())
        return messages

    def status(self) -> dict[str, Any]:
        return {
            "source": self._source, "tables_missing": sorted(ALL_TABLES - self._present), "skipped": self.skipped,
            "last_recorded": None if self._latest is None else self._latest.isoformat(),
        }

    def _seen_at(self, moment: datetime) -> None:
        if self._latest is None or moment > self._latest:
            self._latest = moment

    def _message(self, kind: str, moment: datetime, data: dict[str, Any]) -> Message:
        return Message(kind=kind, ts=moment, source=self._source, mode=self._mode, data=data)

    def _row_messages(self, spec: AppendSource, row: sqlite3.Row, *, pulse: bool) -> list[Message]:
        try:
            moment = parse_timestamp(spec.when(row))
            out: list[Message] = []
            if pulse:
                out.append(self._message(
                    "pipeline_event", moment, {"stage": spec.stage, "table": spec.table, "row_id": row["_rowid"]},
                ))
            if spec.kind is not None and spec.build is not None:
                try:
                    data = spec.build(row, self._names) if spec.names else spec.build(row)
                except NotAnAsset:
                    data = None
                if data is not None:
                    out.append(self._message(spec.kind, moment, data))
            self._seen_at(moment)
            return out
        except (ValueError, KeyError, TypeError) as exc:
            self.skipped += 1
            LOGGER.warning("event=web_row_skipped table=%s row=%s error=%s", spec.table, row["_rowid"], exc)
            return []

    def _mutable_changes(self) -> list[Message]:
        out: list[Message] = []
        for spec in MUTABLE_SOURCES:
            if spec.table not in self._present or not all(table in self._present for table in spec.requires):
                continue
            rows = self._connection.execute(spec.query or f"SELECT * FROM {spec.table}").fetchall()
            slot = f"{spec.table}:{spec.kind}"
            seen = self._seen.setdefault(slot, {})
            last_rows = self._last_rows.setdefault(slot, {})
            current: set[tuple] = set()
            for row in rows:
                key = tuple(row[column] for column in spec.key)
                current.add(key)
                fingerprint = tuple(row)
                if seen.get(key) == fingerprint:
                    continue
                seen[key] = fingerprint
                last_rows[key] = dict(row)
                try:
                    recorded = spec.when(row)
                    moment = parse_timestamp(recorded) if recorded else self._clock()
                    data = spec.build(row, self._names) if spec.names else spec.build(row)
                    out.append(self._message(spec.kind, moment, data))
                    if recorded:
                        self._seen_at(moment)
                except (ValueError, KeyError, TypeError) as exc:
                    self.skipped += 1
                    LOGGER.warning("event=web_row_skipped table=%s key=%s error=%s", spec.table, key, exc)
            if spec.gone is not None:
                for key in [key for key in seen if key not in current]:
                    last = last_rows.pop(key, None)
                    del seen[key]
                    if last is not None:
                        out.append(self._message(spec.kind, self._clock(), spec.gone(last, self._names)))
        return out


class DatabaseSource:
    """A database that may not exist yet: it is opened lazily and read through a `DeltaTracker`."""

    def __init__(
        self, path: str | Path, *, source: str, mode: Mode = "live", snapshot_rows: int = 200, batch_rows: int = 500,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._path = Path(path)
        self._source = source
        self._mode = mode
        self._snapshot_rows = snapshot_rows
        self._batch_rows = batch_rows
        self._clock = clock
        self._tracker: DeltaTracker | None = None
        self._connection: sqlite3.Connection | None = None
        self._state = "missing"
        self._retry_at: datetime | None = None
        self._retry_wait = 0

    def snapshot(self) -> list[Message]:
        self.close()
        return self._open_and_snapshot()

    def poll(self) -> list[Message]:
        if self._tracker is None:
            if self._retry_at is not None and self._clock() < self._retry_at:
                return []
            return self._open_and_snapshot()
        try:
            return self._tracker.poll()
        except sqlite3.Error as exc:
            self.close()
            self._state = f"error: {exc}"
            return []

    def status(self) -> dict[str, Any]:
        detail = self._tracker.status() if self._tracker is not None else {"source": self._source, "last_recorded": None}
        return {**detail, "state": self._state, "file": self._path.name}  # file name only: no absolute path in the live health payload

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
            self._tracker = None

    def _back_off(self) -> None:
        """After a failed open wait 1s, 2s, 4s ... up to 30s before trying again."""
        self._retry_wait = min(max(self._retry_wait * 2, RETRY_FIRST_SECONDS), RETRY_MAX_SECONDS)
        self._retry_at = self._clock() + timedelta(seconds=self._retry_wait)

    def _open_and_snapshot(self) -> list[Message]:
        connection: sqlite3.Connection | None = None
        try:
            connection = open_readonly(self._path)
            tracker = DeltaTracker(
                connection, source=self._source, mode=self._mode, snapshot_rows=self._snapshot_rows,
                batch_rows=self._batch_rows, clock=self._clock,
            )
            try:
                messages = tracker.snapshot()
            except BaseException:
                if connection is not None:
                    connection.close()
                raise
        except FileNotFoundError:
            self._state = "missing"
            self._back_off()
            return []
        except sqlite3.Error as exc:
            self._state = f"error: {exc}"
            self._back_off()
            return []
        self._retry_at = None
        self._retry_wait = 0
        self._connection = connection
        self._tracker = tracker
        self._state = "ok"
        return messages
