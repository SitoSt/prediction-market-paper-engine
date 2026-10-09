"""`prediction-engine memecoin ...` commands: collect, replay, report, compare."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
from datetime import datetime
from pathlib import Path

from prediction_engine.config import load_config
from prediction_engine.service import configure_logging
from prediction_engine.storage import Database

from .collector import Collector
from .http import HttpxJsonClient
from .replay import run_in_memory, run_replay, settings_fingerprint
from .reports import build_meme_report, rug_sensitivity, summarize_trades
from .storage import SnapshotRepository
from .strategies import STRATEGY_NAMES

MEME_DATABASE_NAME = "memecoin.db"


def add_memecoin_parser(commands) -> None:
    memecoin = commands.add_parser("memecoin", help="meme coin pool research (paper only)")
    sub = memecoin.add_subparsers(dest="memecoin_command", required=True)

    def common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--config", type=Path, default=None, help="path to a TOML configuration file")
        parser.add_argument("--data-dir", type=Path, default=None, help="directory holding memecoin.db and replay databases")

    collect = sub.add_parser("collect", help="record public pool snapshots (read only)")
    common(collect)
    collect.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))

    replay = sub.add_parser("replay", help="replay recorded snapshots through one strategy")
    common(replay)
    replay.add_argument("--strategy", default="new_pool_momentum", choices=STRATEGY_NAMES)
    replay.add_argument("--from", dest="start", required=True, help="range start (ISO-8601 with timezone)")
    replay.add_argument("--to", dest="end", required=True, help="range end (ISO-8601 with timezone)")
    replay.add_argument("--run-id", default=None)

    report = sub.add_parser("report", help="report a replay run")
    common(report)
    report.add_argument("--run-id", required=True)
    report.add_argument("--rug-rates", default=None, help="comma-separated rug rates for a sensitivity table (needs --from/--to)")
    report.add_argument("--from", dest="start", default=None)
    report.add_argument("--to", dest="end", default=None)

    compare = sub.add_parser("compare", help="replay the same range once per strategy and list the results side by side")
    common(compare)
    compare.add_argument("--strategies", required=True, help="comma-separated strategy names")
    compare.add_argument("--from", dest="start", required=True)
    compare.add_argument("--to", dest="end", required=True)


def _load(parser, args):
    try:
        settings = load_config(args.config)
    except ValueError as exc:
        parser.error(str(exc))
    data_dir = args.data_dir if args.data_dir is not None else settings.data_dir
    return settings.memecoin, data_dir


def _open_source(parser, data_dir: Path) -> Database:
    try:
        return Database.open_readonly(data_dir / MEME_DATABASE_NAME)
    except (FileNotFoundError, RuntimeError) as exc:
        parser.error(str(exc))


def run_memecoin(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    from prediction_engine.cli import _parse_instant  # lazy: cli imports this module

    command = args.memecoin_command
    settings, data_dir = _load(parser, args)
    if command == "collect":
        _collect(settings, data_dir, args.log_level)
    elif command == "replay":
        start, end = _parse_instant(parser, "--from", args.start), _parse_instant(parser, "--to", args.end)
        _replay(parser, settings, data_dir, args, start, end)
    elif command == "report":
        _report(parser, settings, data_dir, args, _parse_instant)
    elif command == "compare":
        start, end = _parse_instant(parser, "--from", args.start), _parse_instant(parser, "--to", args.end)
        _compare(parser, settings, data_dir, args, start, end)


def _collect(settings, data_dir: Path, log_level: str) -> None:
    configure_logging(log_level)
    database = Database.open(data_dir / MEME_DATABASE_NAME)
    http = HttpxJsonClient(min_interval_seconds=settings.request_interval_seconds)
    collector = Collector(settings, http, SnapshotRepository(database))

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for number in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(number, stop.set)
            except (NotImplementedError, ValueError):
                pass
        try:
            await collector.run(stop)
        finally:
            await http.aclose()

    try:
        asyncio.run(main())
    finally:
        stats = getattr(collector, "stats", None)
        logging.getLogger("prediction_engine.memecoin").info("event=memecoin_collect_exit stats=%s", dict(stats or {}))
        database.close()


def _replay(parser, settings, data_dir: Path, args, start: datetime, end: datetime) -> None:
    if end < start:
        parser.error("--to must not be earlier than --from")
    run_id = args.run_id or f"memecoin-{args.strategy}-{start:%Y%m%dT%H%M%S}-{settings_fingerprint(settings)[:8]}"
    target = data_dir / f"{run_id}.db"
    source = _open_source(parser, data_dir)
    try:
        result = run_replay(settings, args.strategy, source, start, end, target_path=target, run_id=run_id)
    except FileExistsError as exc:
        parser.error(f"{exc}; choose another --run-id")
    finally:
        source.connection.close()
    database = Database.open_readonly(target)
    try:
        payload = build_meme_report(database, run_id, settings)
    finally:
        database.connection.close()
    payload["database"] = str(target)
    payload["snapshots"] = result.snapshots
    payload["skipped_malformed"] = result.skipped
    if result.warnings:
        payload["warnings"] = result.warnings
    print(json.dumps(payload, indent=2))


def _find_run_database(data_dir: Path, run_id: str) -> Path | None:
    for candidate in (data_dir / f"{run_id}.db", data_dir / MEME_DATABASE_NAME):
        if not candidate.exists():
            continue
        try:
            database = Database.open_readonly(candidate)
        except RuntimeError:
            continue
        try:
            if database.connection.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone():
                return candidate
        finally:
            database.connection.close()
    return None


def _report(parser, settings, data_dir: Path, args, parse_instant) -> None:
    path = _find_run_database(data_dir, args.run_id)
    if path is None:
        print(json.dumps({"error": f"unknown run: {args.run_id}"}, indent=2))
        return
    database = Database.open_readonly(path)
    try:
        payload = build_meme_report(database, args.run_id, settings)
        strategy = database.connection.execute("SELECT strategy FROM runs WHERE run_id = ?", (args.run_id,)).fetchone()[0]
    finally:
        database.connection.close()
    payload["database"] = str(path)
    if args.rug_rates is not None:
        if args.start is None or args.end is None:
            parser.error("--rug-rates requires --from and --to")
        try:
            rates = [float(part) for part in args.rug_rates.split(",") if part.strip()]
        except ValueError:
            parser.error("--rug-rates must be comma-separated numbers")
        if not rates or any(not 0 <= rate <= 1 for rate in rates):
            parser.error("--rug-rates needs at least one number between 0 and 1")
        start, end = parse_instant(parser, "--from", args.start), parse_instant(parser, "--to", args.end)
        source = _open_source(parser, data_dir)
        try:
            payload["rug_sensitivity"] = rug_sensitivity(settings, strategy.removeprefix("meme:"), source, start, end, rates)
        finally:
            source.connection.close()
        payload["rug_sensitivity_note"] = "all requested rates are listed in request order; none is selected as best"
    print(json.dumps(payload, indent=2))


def _compare(parser, settings, data_dir: Path, args, start: datetime, end: datetime) -> None:
    names = [name.strip() for name in args.strategies.split(",") if name.strip()]
    unknown = [name for name in names if name not in STRATEGY_NAMES]
    if not names or unknown or len(set(names)) != len(names):
        parser.error(f"--strategies needs distinct known names ({', '.join(STRATEGY_NAMES)}); got {args.strategies!r}")
    source = _open_source(parser, data_dir)
    entries = []
    try:
        for name in names:
            trades = run_in_memory(settings, name, source, start, end, run_id=f"compare-{name}")
            summary = summarize_trades(trades, settings)
            entries.append({
                "strategy": name, "positions": summary["positions"], "pnl": summary["pnl"], "costs": summary["costs"],
                "rejections": summary["rejections"], "rug_like": summary["rug_like"], "caveats": summary["caveats"],
            })
    finally:
        source.connection.close()
    print(json.dumps({
        "range": {"from": start.isoformat(), "to": end.isoformat()}, "strategies": entries,
        "assumptions": summarize_trades([], settings)["assumptions"],
        "note": "same recording, settings and costs for every strategy; no strategy is selected as best",
    }, indent=2))
