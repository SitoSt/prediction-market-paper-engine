"""Replay the same range once per strategy and put the headline numbers side by side.

Every strategy runs ALONE in its own replay database, so each number is
attributable to one strategy. Entries keep the requested order and no entry is
ever chosen as best; each carries the report's own caveats.
"""

from __future__ import annotations

import asyncio
import tempfile
from datetime import datetime
from pathlib import Path

from prediction_engine.analysis.reports import build_report
from prediction_engine.config import AppConfig
from prediction_engine.storage import Database, MarketRepository
from prediction_engine.strategies.registry import StrategyRegistry

COMPARE_NOTE = (
    "strategies are listed in the requested order; none is selected as best. Each ran alone on the same recorded "
    "range with the same config. Compare only within one range, and keep calibration and holdout ranges separate."
)


def replay_one(
    config: AppConfig, source: Database, markets, strategy, *, database_path: Path, run_id: str,
    start: datetime, end: datetime, extra_metrics: dict[str, object] | None = None,
):
    """Replay ``[start, end]`` through exactly one strategy into ``database_path``."""
    from prediction_engine.replay import ReplayRunner, load_replay_items

    metrics = {
        "source_database": Path(source.path).name,
        "range_start": start.isoformat(), "range_end": end.isoformat(),
        "strategy": strategy.name, "strategy_version": strategy.version, **(extra_metrics or {}),
    }
    runner = ReplayRunner(
        config, markets=markets, database_path=database_path, run_id=run_id, strategies=[strategy], metrics=metrics,
    )
    return asyncio.run(runner.run(load_replay_items(source, start, end), 0.0, started_at=start))


def compare_strategies(
    config: AppConfig, source_path: Path, start: datetime, end: datetime, names: list[str],
    registry: StrategyRegistry, *, output_dir: Path | None = None,
) -> dict[str, object]:
    """One entry per requested name (duplicates rejected), headline numbers from ``build_report``."""
    if not names:
        raise ValueError("at least one strategy is required")
    if len(set(names)) != len(names):
        raise ValueError("strategy names must be unique")
    strategies = [registry.create(name, config.strategy) for name in names]  # fail before any replay
    entries: list[dict[str, object]] = []
    source = Database.open_readonly(source_path)
    try:
        markets = MarketRepository(source).load_all()
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(output_dir) if output_dir is not None else Path(scratch)
            directory.mkdir(parents=True, exist_ok=True)
            for strategy in strategies:
                run_id = f"compare-{strategy.name}-{start:%Y%m%dT%H%M%S}"
                path = directory / f"{run_id}.db"
                replay_one(config, source, markets, strategy, database_path=path, run_id=run_id, start=start, end=end)
                replayed = Database.open_readonly(path)
                try:
                    report = build_report(replayed, run_id)
                finally:
                    replayed.connection.close()
                entry: dict[str, object] = {
                    "strategy": strategy.name, "version": strategy.version, "run_id": run_id,
                    "source": registry.source(strategy.name),
                    "opportunities_seen": report.opportunities["seen"],
                    "fills": report.execution["fills"], "fees": report.execution["fees"],
                    "realized_pnl": report.pnl["realized_pnl"], "marked_pnl": report.pnl["marked_pnl_vs_bankroll"],
                    "rejected_by_reason": report.decisions["rejected_by_reason"], "caveats": report.caveats,
                }
                if output_dir is not None:
                    entry["database"] = str(path)
                entries.append(entry)
    finally:
        source.connection.close()
    return {
        "range": {"from": start.isoformat(), "to": end.isoformat()},
        "strategies": entries, "note": COMPARE_NOTE,
    }
