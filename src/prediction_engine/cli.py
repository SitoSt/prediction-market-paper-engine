"""Command-line interface for paper collection and analysis workflows."""

import argparse
import asyncio
import json
import logging
import signal
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from prediction_engine.config import load_config
from prediction_engine.replay import ReplayRunner, load_replay_items
from prediction_engine.service import (
    DEFAULT_DATABASE_NAME,
    RecordService,
    configure_logging,
)
from prediction_engine.storage import Database, MarketRepository
from prediction_engine.strategies import config_fingerprint
from prediction_engine.venues.transports import HttpxTransport, WebsocketsTransport


def _non_negative_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prediction-engine", description="Paper-only prediction market research")
    commands = parser.add_subparsers(dest="command", required=True)
    record = commands.add_parser("record", help="record public market data and paper activity")
    record.add_argument("--config", type=Path, default=None, help="path to a TOML configuration file")
    record.add_argument("--data-dir", type=Path, default=None, help="override the configured storage directory")
    record.add_argument("--resume", default=None, help="resume an existing run id instead of starting a new run")
    record.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    status = commands.add_parser("status", help="show the latest or a specific paper run without modifying it")
    status.add_argument("--config", type=Path, default=None, help="path to a TOML configuration file")
    status.add_argument("--data-dir", type=Path, default=None, help="override the configured storage directory")
    status.add_argument("--run-id", default=None, help="inspect a specific run id instead of the latest")
    replay = commands.add_parser("replay", help="replay a recorded time range")
    replay.add_argument("--from", dest="start", required=True, help="range start (ISO-8601)")
    replay.add_argument("--to", dest="end", required=True, help="range end (ISO-8601)")
    replay.add_argument("--speed", type=_non_negative_float, default=0, help="playback multiplier; 0 is instantaneous")
    replay.add_argument("--config", type=Path, default=None, help="path to a TOML configuration file")
    replay.add_argument("--data-dir", type=Path, default=None, help="directory holding paper.db; the replay run is written beside it")
    replay.add_argument("--run-id", default=None, help="replay run id (default derived from the range and config)")
    report = commands.add_parser("report", help="summarize a paper run")
    report.add_argument("--run-id", required=True)
    return parser


def _run_record(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    try:
        config = load_config(args.config)
    except ValueError as exc:
        parser.error(str(exc))
    if args.data_dir is not None:
        config = config.model_copy(update={"data_dir": args.data_dir})
    configure_logging(args.log_level)
    service = RecordService(
        config,
        market_ws_transport=WebsocketsTransport(),
        discovery_transport=HttpxTransport(),
        reference_ws_transport=WebsocketsTransport(),
    )

    async def _main() -> str:
        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signal_number in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signal_number, stop_event.set)
            except (NotImplementedError, ValueError):
                # Signals are unavailable on some platforms (e.g. Windows loops);
                # the run still ends when the feeds close.
                pass
        return await service.run(resume_run_id=args.resume, stop_event=stop_event)

    run_id = asyncio.run(_main())
    logging.getLogger("prediction_engine.service").info(f"event=record_command_exit run_id={run_id}")


def _status_payload(database_path: Path, run_id: str | None) -> dict[str, object]:
    """Summarize a run read-only; an ``error`` key replaces the summary when nothing is found."""
    if not database_path.exists():
        return {"error": f"no paper database at {database_path}"}
    connection = sqlite3.connect(f"file:{database_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        if run_id is None:
            run = connection.execute("SELECT * FROM runs ORDER BY started_at DESC, run_id DESC LIMIT 1").fetchone()
        else:
            run = connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if run is None:
            return {"error": "no paper runs recorded" if run_id is None else f"unknown run: {run_id}"}
        counts = connection.execute(
            """SELECT
                (SELECT COUNT(*) FROM positions WHERE run_id = :run AND quantity != '0') AS open_positions,
                (SELECT COUNT(*) FROM fills WHERE run_id = :run) AS fills,
                (SELECT COUNT(*) FROM intents WHERE run_id = :run) AS intents,
                (SELECT MAX(received_timestamp) FROM raw_events) AS last_event_at""",
            {"run": run["run_id"]},
        ).fetchone()
        return {
            "run_id": run["run_id"],
            "strategy": run["strategy"],
            "strategy_version": run["strategy_version"],
            "status": run["status"],
            "stop_reason": run["stop_reason"],
            "started_at": run["started_at"],
            "ended_at": run["ended_at"],
            "bankroll": run["bankroll"],
            "open_positions": counts["open_positions"],
            "fills": counts["fills"],
            "intents": counts["intents"],
            "last_event_at": counts["last_event_at"],
        }
    finally:
        connection.close()


def _run_status(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    try:
        config = load_config(args.config)
    except ValueError as exc:
        parser.error(str(exc))
    data_dir = args.data_dir if args.data_dir is not None else config.data_dir
    print(json.dumps(_status_payload(data_dir / DEFAULT_DATABASE_NAME, args.run_id), indent=2))


def _parse_instant(parser: argparse.ArgumentParser, flag: str, value: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        parser.error(f"{flag} must be an ISO-8601 timestamp: {value!r}")
    if moment.tzinfo is None or moment.utcoffset() is None:
        parser.error(f"{flag} must include a timezone (for example 2026-01-01T00:00:00Z): {value!r}")
    return moment.astimezone(UTC)


def _run_replay(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    start = _parse_instant(parser, "--from", args.start)
    end = _parse_instant(parser, "--to", args.end)
    if end < start:
        parser.error("--to must not be earlier than --from")
    try:
        config = load_config(args.config)
    except ValueError as exc:
        parser.error(str(exc))
    data_dir = args.data_dir if args.data_dir is not None else config.data_dir
    run_id = args.run_id or f"replay-{start:%Y%m%dT%H%M%S}-{config_fingerprint(config)[:8]}"
    target = data_dir / f"{run_id}.db"
    try:
        source = Database.open_readonly(data_dir / DEFAULT_DATABASE_NAME)
    except (FileNotFoundError, RuntimeError) as exc:
        parser.error(str(exc))
    try:
        markets = MarketRepository(source).load_all()
        runner = ReplayRunner(
            config, markets=markets, database_path=target, run_id=run_id,
            metrics={"source_database": DEFAULT_DATABASE_NAME, "range_start": start.isoformat(), "range_end": end.isoformat(),
                     "speed": args.speed},
        )
        asyncio.run(runner.run(load_replay_items(source, start, end), args.speed, started_at=start))
    except FileExistsError as exc:
        parser.error(f"{exc}; choose another --run-id")
    finally:
        source.connection.close()
    summary = _status_payload(target, run_id)
    summary["database"] = str(target)
    print(json.dumps(summary, indent=2))


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "record":
        _run_record(parser, args)
        return
    if args.command == "status":
        _run_status(parser, args)
        return
    if args.command == "replay":
        _run_replay(parser, args)
        return
    parser.error(f"{args.command} service is not implemented")
