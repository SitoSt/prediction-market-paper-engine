"""Deterministic replay of stored pool snapshots through the paper engine.

Snapshots are processed in receipt order (insertion id breaks ties). The source recording is only
read; a replay writes a NEW database and refuses to overwrite one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from prediction_engine.config import MemecoinSettings
from prediction_engine.domain import StrategyRun
from prediction_engine.storage import Database, LedgerRepository

from .engine import MemeEngine
from .models import MemeTrade, PoolSnapshot, usd
from .normalize import SOURCE, parse_pool
from .storage import SnapshotRepository, TradeRepository
from .strategies import build_strategy


@dataclass(frozen=True)
class ReplayResult:
    run_id: str
    snapshots: int
    skipped: int
    warnings: list[str] = field(default_factory=list)


def settings_fingerprint(settings: MemecoinSettings) -> str:
    """Hash of the settings that shape a replay. API keys are excluded: they change with the environment, not the run."""
    return hashlib.sha256(
        settings.model_dump_json(exclude={"jupiter_api_key", "coingecko_demo_api_key"}).encode()).hexdigest()[:16]


def _iterate(source: Database, start: datetime, end: datetime, counters: dict[str, int]) -> Iterator[PoolSnapshot]:
    repository = SnapshotRepository(source)
    for stored in repository.iter_range(start, end, source=SOURCE):
        snapshot = parse_pool(stored.raw, stored.network, stored.received, stored.source)
        if snapshot is None:
            counters["skipped"] += 1
            continue
        counters["snapshots"] += 1
        yield snapshot
    counters["corrupt"] = repository.corrupt_rows


def load_snapshots(source: Database, start: datetime, end: datetime) -> Iterator[PoolSnapshot]:
    return _iterate(source, start, end, {"snapshots": 0, "skipped": 0})


def run_in_memory(
    settings: MemecoinSettings, strategy_name: str, source: Database, start: datetime, end: datetime,
    *, run_id: str = "memory",
) -> list[MemeTrade]:
    """Replay without persisting anything; used by comparisons and sensitivity runs."""
    engine = MemeEngine(settings, build_strategy(strategy_name, settings), run_id=run_id)
    for snapshot in load_snapshots(source, start, end):
        engine.process(snapshot)
    engine.finish()
    return engine.trades


def run_replay(
    settings: MemecoinSettings, strategy_name: str, source: Database, start: datetime, end: datetime,
    *, target_path: Path, run_id: str,
) -> ReplayResult:
    strategy = build_strategy(strategy_name, settings)          # fail before touching the filesystem
    target_path = Path(target_path)
    if target_path.exists():
        raise FileExistsError(f"replay database already exists: {target_path}")
    target = Database.open(target_path)
    ledger = LedgerRepository(target)
    ledger.record_run(StrategyRun(
        run_id=run_id, strategy=f"meme:{strategy.name}", strategy_version=strategy.version, started_at=start,
        bankroll=usd(settings.bankroll_usd), status="running",
        metrics={
            "mode": "memecoin-replay", "settings_fingerprint": settings_fingerprint(settings),
            "range_start": start.isoformat(), "range_end": end.isoformat(), "rug_rate": settings.rug_rate,
            "seed": settings.seed, "latency_seconds": settings.latency_seconds,
        },
    ))
    engine = MemeEngine(settings, strategy, run_id=run_id, trades=TradeRepository(target))
    counters = {"snapshots": 0, "skipped": 0, "corrupt": 0}
    last = start
    try:
        for snapshot in _iterate(source, start, end, counters):
            engine.process(snapshot)
            last = snapshot.received_timestamp
        engine.finish()
    except BaseException as exc:
        ledger.close_run(run_id, ended_at=last, status="failed", stop_reason=type(exc).__name__)
        target.close()
        raise
    ledger.close_run(run_id, ended_at=last, status="completed", stop_reason="replay_complete")
    target.checkpoint()
    target.close()
    warnings = [] if counters["snapshots"] else ["no snapshots fall in the range: nothing was simulated"]
    if counters["corrupt"]:
        warnings.append(f"{counters['corrupt']} corrupt stored row(s) could not be decoded and were skipped")
    return ReplayResult(run_id, counters["snapshots"], counters["skipped"] + counters["corrupt"], warnings)
