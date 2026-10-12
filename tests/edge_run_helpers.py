"""A small but complete world for the end-to-end evaluation tests (plan D): a feed backup with two real signals."""

from __future__ import annotations

import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from edge_helpers import write_series
from memecoin_helpers import NOW
from operator_helpers import op_settings
from slot_helpers import BASE

from prediction_engine.memecoin.operator_run import replay_range
from prediction_engine.memecoin.slots import slot_start
from prediction_engine.storage import Database

SEED = 20261012
SLOTS = 1000                                      # 300 of warm-up, the signals, and more than 576 slots after them (48 h)
CROWD = {f"poolC{i}": f"mintC{i}" for i in range(12)}
POOLS = {"poolY": "mintY", "poolZ": "mintZ", **CROWD}


def moves(pool: str, k: int) -> str:
    """Y breaks its 24 h high at k=300 and stays there; Z falls 15 % at k=305 and stays; the crowd is flat."""
    if pool == "poolY" and k >= 300:
        return "1.03"
    if pool == "poolZ" and k >= 305:
        return "0.85"
    return "1.00"


@dataclass(frozen=True)
class World:
    backup: Path
    start: datetime
    end: datetime
    settings: object
    run_id: str | None


def build_world(directory: Path, *, with_run: bool = True, name: str = "memecoin", forget: str | None = None) -> World:
    """A feed written row by row, an operator replay stored in the same database (when asked) and a `.backup` copy.
    `forget` names a strategy whose signals are deleted from the run afterwards (to get an inexact conciliation)."""
    live = directory / f"{name}.db"
    db = Database.open(live)
    write_series(db, POOLS, range(SLOTS), price=moves)
    db.connection.execute(                                    # the signals are on 2026-10-10: a day the feed covered 99 %
        "INSERT INTO feed_coverage(day, expected, covered, pools, computed_at) VALUES ('2026-10-10', 1000, 990, 14, ?)",
        (NOW.isoformat(),))
    settings = op_settings()
    start, end = slot_start(BASE + 300), slot_start(BASE + SLOTS - 1)
    run_id = None
    if with_run:
        run_id = "operator-run"
        target = Database.open(live)                          # a second connection writes the run next to the feed
        replay_range(settings, db, target, run_id=run_id, start=start, end=end)
        target.close()
    if forget is not None:
        db.connection.execute("DELETE FROM operator_signals WHERE strategy = ?", (forget,))
    backup = directory / f"{name}.backup"
    db.backup(backup)
    db.close()
    assert NOW < start
    return World(backup, start, end, settings, run_id)


def only_files(directory: Path) -> set[str]:
    return {str(p.relative_to(directory)) for p in directory.rglob("*") if p.is_file()}


def without_operator_tables(world: World, directory: Path) -> Path:
    """A copy of the backup whose operator run table is gone (a backup taken before the operator existed)."""
    copy = directory / "old.backup"
    shutil.copyfile(world.backup, copy)
    connection = sqlite3.connect(copy)
    connection.execute("DROP TABLE operator_runs")
    connection.commit()
    connection.close()
    assert not list(directory.glob("old.backup-*"))                                  # no -wal left: not a live file
    return copy
