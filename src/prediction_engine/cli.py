"""Command-line interface for paper collection and analysis workflows."""

import argparse
import asyncio
import logging
import signal
from pathlib import Path

from prediction_engine.config import load_config
from prediction_engine.service import RecordService, configure_logging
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
    replay = commands.add_parser("replay", help="replay a recorded time range")
    replay.add_argument("--from", dest="start", required=True, help="range start (ISO-8601)")
    replay.add_argument("--to", dest="end", required=True, help="range end (ISO-8601)")
    replay.add_argument("--speed", type=_non_negative_float, default=0, help="playback multiplier; 0 is instantaneous")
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


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "record":
        _run_record(parser, args)
        return
    parser.error(f"{args.command} service is not implemented")
