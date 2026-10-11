"""Persistence for the operator v2 (plan C, migration v9). The operator only writes; reports and the web only read.

Every write is idempotent: a restart replays the run's own recorded rows from its first snapshot, so the same trade
or signal is written again. A row that already exists must be identical; a different one raises `ReplayDivergence`
(the code or the data changed under a recorded run, and history is never rewritten silently).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import NamedTuple

from prediction_engine.storage import Database

from .models import MemeTrade
from .plan import TradePlan
from .strategies_v2 import SignalRecord


class ReplayDivergence(RuntimeError):
    """A row recorded earlier for this run differs from the one produced now."""


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _opt_ts(value: datetime | None) -> str | None:
    return None if value is None else _ts(value)


def _plain(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return _ts(value)
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


def to_json(value) -> str:
    """Canonical JSON of a dataclass or dict: Decimal as text, datetimes as UTC ISO, timedeltas as seconds."""
    data = asdict(value) if hasattr(value, "__dataclass_fields__") else value
    return json.dumps(_plain(data), sort_keys=True, separators=(",", ":"))


class OperatorRun(NamedTuple):
    run_id: str
    started_at: datetime
    first_snapshot_id: int
    settings_fingerprint: str
    strategies: tuple[str, ...]
    status: str
    heartbeat_at: datetime | None
    last_event_at: datetime | None
    stop_reason: str | None
    last_snapshot_id: int | None = None        # the run's last raw row, set when it stops; None while it runs


@dataclass(frozen=True)
class PositionRow:
    position_id: str
    network: str
    pool_address: str
    opened_at: datetime
    quantity: Decimal
    entry_price_usd: Decimal
    exit_pending: bool
    stuck: bool
    verify_state: str
    verify_since: datetime | None


def _dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


class OperatorStore:
    def __init__(self, database: Database):
        self.database = database
        self._depth = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """One atomic unit (nested calls join the outer one)."""
        connection = self.database.connection
        if self._depth == 0:
            connection.execute("BEGIN IMMEDIATE")
        self._depth += 1
        try:
            yield
        except BaseException:
            self._depth -= 1
            if self._depth == 0:
                connection.execute("ROLLBACK")
            raise
        self._depth -= 1
        if self._depth == 0:
            connection.execute("COMMIT")

    # ------------------------------------------------------------------ runs

    def begin_run(self, run_id: str, started_at: datetime, first_snapshot_id: int, fingerprint: str,
                  strategies: tuple[str, ...]) -> None:
        self.database.connection.execute(
            """INSERT INTO operator_runs(run_id, started_at, first_snapshot_id, settings_fingerprint, strategies_json,
               status) VALUES (?, ?, ?, ?, ?, 'running')""",
            (run_id, _ts(started_at), first_snapshot_id, fingerprint, json.dumps(list(strategies))))

    def run(self, run_id: str) -> OperatorRun | None:
        row = self.database.connection.execute("SELECT * FROM operator_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        columns = row.keys()                      # a read-only v9 source created before the column may lack it
        return OperatorRun(row["run_id"], datetime.fromisoformat(row["started_at"]), row["first_snapshot_id"],
                           row["settings_fingerprint"], tuple(json.loads(row["strategies_json"])), row["status"],
                           _dt(row["heartbeat_at"]), _dt(row["last_event_at"]), row["stop_reason"],
                           row["last_snapshot_id"] if "last_snapshot_id" in columns else None)

    def run_bound(self, run_id: str) -> int | None:
        """The last raw row that belongs to the run: the one stored when it stopped or, for a run that never closed
        (a crash), the row right before the first row of the next run started after it; None = up to the end."""
        run = self.run(run_id)
        if run is None or run.last_snapshot_id is not None:
            return None if run is None else run.last_snapshot_id
        row = self.database.connection.execute(
            "SELECT MIN(first_snapshot_id) FROM operator_runs WHERE started_at > ?", (_ts(run.started_at),)).fetchone()
        return None if row[0] is None else int(row[0]) - 1

    def latest_snapshot_id(self) -> int:
        row = self.database.connection.execute("SELECT COALESCE(MAX(snapshot_id), 0) FROM meme_snapshots").fetchone()
        return int(row[0])

    def mark_running(self, run_id: str) -> None:
        self.database.connection.execute(
            """UPDATE operator_runs SET status = 'running', stopped_at = NULL, stop_reason = NULL, last_snapshot_id = NULL
               WHERE run_id = ?""",
            (run_id,))

    def heartbeat(self, run_id: str, at: datetime, *, last_event_at: datetime | None = None) -> None:
        """`at` is wall-clock time (is the process alive?); `last_event_at` is the newest observation processed."""
        self.database.connection.execute(
            "UPDATE operator_runs SET heartbeat_at = ?, last_event_at = COALESCE(?, last_event_at) WHERE run_id = ?",
            (_ts(at), _opt_ts(last_event_at), run_id))

    def close_run(self, run_id: str, at: datetime, status: str, reason: str, *,
                  last_snapshot_id: int | None = None) -> None:
        """`last_snapshot_id` bounds the run's rows for later replays and resumes (other writers may follow)."""
        self.database.connection.execute(
            "UPDATE operator_runs SET status = ?, stopped_at = ?, stop_reason = ?, last_snapshot_id = ? WHERE run_id = ?",
            (status, _ts(at), reason, last_snapshot_id, run_id))

    # ---------------------------------------------------------------- trades

    def record_trade(self, run_id: str, strategy: str, trade: MemeTrade, sol_usd: Decimal | None,
                     plan: TradePlan | None) -> None:
        values = (trade.position_id, trade.side, trade.status, trade.reason,
                  None if sol_usd is None else str(sol_usd), None if plan is None else to_json(plan),
                  trade.model_dump_json())
        connection = self.database.connection
        cursor = connection.execute(
            """INSERT INTO operator_trades(run_id, strategy, trade_id, position_id, side, status, reason, sol_usd,
               plan_json, trade_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(run_id, strategy, trade_id) DO NOTHING""", (run_id, strategy, trade.trade_id, *values))
        if cursor.rowcount == 0:
            row = connection.execute(
                """SELECT position_id, side, status, reason, sol_usd, plan_json, trade_json FROM operator_trades
                   WHERE run_id = ? AND strategy = ? AND trade_id = ?""", (run_id, strategy, trade.trade_id)).fetchone()
            if tuple(row) != values:
                raise ReplayDivergence(f"trade {trade.trade_id} of {strategy} differs from the recorded one")

    def trades(self, run_id: str, strategy: str | None = None) -> list[MemeTrade]:
        clause, extra = ("AND strategy = ?", (strategy,)) if strategy is not None else ("", ())
        rows = self.database.connection.execute(
            f"SELECT trade_json FROM operator_trades WHERE run_id = ? {clause} ORDER BY row_id", (run_id, *extra))
        return [MemeTrade.model_validate_json(row["trade_json"]) for row in rows]

    # --------------------------------------------------------------- signals

    def record_signal(self, run_id: str, record: SignalRecord, outcome: str, position_id: str | None) -> None:
        payload = to_json(record)
        connection = self.database.connection
        cursor = connection.execute(
            """INSERT INTO operator_signals(run_id, signal_id, strategy, mint, pool_address, slot, decided_at,
               record_json, outcome, position_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(run_id, signal_id) DO NOTHING""",
            (run_id, record.signal_id, record.strategy, record.mint, record.pool_address, record.slot,
             _ts(record.decided_at), payload, outcome, position_id))
        if cursor.rowcount == 0:
            row = connection.execute(
                """SELECT record_json, outcome, position_id, buy_trade_id FROM operator_signals
                   WHERE run_id = ? AND signal_id = ?""", (run_id, record.signal_id)).fetchone()
            # a queued signal may already carry its resolution (`resolve_signal` replaced `queued` with the result)
            same_outcome = row["outcome"] == outcome or (outcome == "queued" and row["buy_trade_id"] is not None)
            if row["record_json"] != payload or row["position_id"] != position_id or not same_outcome:
                raise ReplayDivergence(f"signal {record.signal_id} differs from the recorded one")

    def resolve_signal(self, run_id: str, strategy: str, position_id: str, outcome: str, trade_id: str,
                       executed_at: datetime) -> None:
        """The queued buy behind a signal was filled or rejected at execution. A signal already resolved must be
        resolved identically (a replay writes it again); a different result raises `ReplayDivergence`."""
        connection = self.database.connection
        where, keys = "WHERE run_id = ? AND strategy = ? AND position_id = ?", (run_id, strategy, position_id)
        resolution = (outcome, trade_id, _ts(executed_at))
        for row in connection.execute(
                f"SELECT signal_id, outcome, buy_trade_id, executed_at FROM operator_signals {where}", keys):
            if row["buy_trade_id"] is not None and tuple(row)[1:] != resolution:
                raise ReplayDivergence(f"signal {row['signal_id']} was resolved differently")
        connection.execute(f"UPDATE operator_signals SET outcome = ?, buy_trade_id = ?, executed_at = ? {where}",
                           (*resolution, *keys))

    def signals(self, run_id: str) -> list[dict]:
        rows = self.database.connection.execute(
            "SELECT * FROM operator_signals WHERE run_id = ? ORDER BY decided_at, signal_id", (run_id,))
        return [dict(row) for row in rows]

    # ------------------------------------------------------------ portfolios

    def save_portfolio(self, run_id: str, strategy: str, *, capital_sol: Decimal, cash_sol: Decimal,
                       locked_sol: Decimal, equity_sol: Decimal, halted: bool, halted_at: datetime | None,
                       positions: list[PositionRow], updated_at: datetime) -> None:
        connection = self.database.connection
        connection.execute(
            """INSERT OR REPLACE INTO operator_portfolios(run_id, strategy, capital_sol, cash_sol, locked_sol, equity_sol,
               halted, halted_at, open_positions, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, strategy, str(capital_sol), str(cash_sol), str(locked_sol), str(equity_sol), int(halted),
             _opt_ts(halted_at), len(positions), _ts(updated_at)))
        connection.execute("DELETE FROM operator_positions WHERE run_id = ? AND strategy = ?", (run_id, strategy))
        connection.executemany(
            """INSERT INTO operator_positions(run_id, strategy, position_id, network, pool_address, opened_at, quantity,
               entry_price_usd, exit_pending, stuck, verify_state, verify_since) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [(run_id, strategy, p.position_id, p.network, p.pool_address, _ts(p.opened_at), str(p.quantity),
              str(p.entry_price_usd), int(p.exit_pending), int(p.stuck), p.verify_state, _opt_ts(p.verify_since))
             for p in positions])

    def portfolios(self, run_id: str) -> list[dict]:
        rows = self.database.connection.execute(
            "SELECT * FROM operator_portfolios WHERE run_id = ? ORDER BY strategy", (run_id,))
        return [dict(row) for row in rows]

    def positions(self, run_id: str) -> list[dict]:
        rows = self.database.connection.execute(
            "SELECT * FROM operator_positions WHERE run_id = ? ORDER BY strategy, position_id", (run_id,))
        return [dict(row) for row in rows]
