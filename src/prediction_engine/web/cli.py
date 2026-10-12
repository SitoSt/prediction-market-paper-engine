"""`prediction-engine web`: serve the read-only live dashboard. It reads recorded data and never writes."""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import signal
import sys
from pathlib import Path

from prediction_engine.config import load_config

from .deltas import DatabaseSource
from .demo import ReplaySource, recorded_messages, synthetic_messages
from .messages import Mode
from .readers import open_readonly
from .server import STATIC_DIR, Source, WebServer

DEFAULT_PORT = 8765
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
PAPER_DATABASE = "paper.db"
MEMECOIN_DATABASE = "memecoin.db"


def add_web_parser(commands: argparse._SubParsersAction) -> None:
    web = commands.add_parser("web", help="serve the read-only live dashboard (never writes; paper data only)")
    web.add_argument("--config", type=Path, default=None, help="path to a TOML configuration file")
    web.add_argument("--data-dir", type=Path, default=None, help="directory holding paper.db and memecoin.db")
    web.add_argument("--host", default="127.0.0.1", help="interface to listen on (default loopback; reach it through an SSH or Tailscale tunnel)")
    web.add_argument("--port", type=int, default=DEFAULT_PORT)
    web.add_argument("--demo", nargs="?", const="replay", choices=("replay", "synthetic"), default=None,
                     help="replay recorded snapshots (default) or generate clearly labelled synthetic data; no live data is read")
    web.add_argument("--speed", type=float, default=10.0, help="demo playback speed multiplier")
    web.add_argument("--poll-interval", type=float, default=0.5, help="seconds between database polls")
    web.add_argument("--allow-origin", action="append", default=[], metavar="ORIGIN",
                     help="extra browser origin allowed to open the WebSocket (repeatable), e.g. http://localhost:9000 for a tunnel on another port")
    web.add_argument("--static-dir", type=Path, default=None, help="serve this UI build instead of the packaged one")
    web.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))


def exposure_warning(host: str) -> str | None:
    if host in LOOPBACK_HOSTS:
        return None
    return (f"WARNING: listening on {host} exposes portfolio data with no authentication. "
            "Prefer 127.0.0.1 and reach it through an SSH or Tailscale tunnel.")


def validate_numbers(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not math.isfinite(args.speed) or args.speed <= 0:
        parser.error("--speed must be a positive finite number")
    if not math.isfinite(args.poll_interval) or args.poll_interval <= 0:
        parser.error("--poll-interval must be a positive finite number")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")


def build_sources(parser: argparse.ArgumentParser, args: argparse.Namespace, data_dir: Path) -> tuple[list[Source], Mode]:
    validate_numbers(parser, args)
    if args.demo == "synthetic":
        return [ReplaySource(synthetic_messages(), speed=args.speed, label="synthetic")], "synthetic"
    if args.demo == "replay":
        path = data_dir / MEMECOIN_DATABASE
        try:
            connection = open_readonly(path, immutable=True)
        except FileNotFoundError:
            parser.error(f"no recorded snapshots at {path}; use --demo synthetic or --data-dir")
        try:
            messages = recorded_messages(connection)
        finally:
            connection.close()
        if not messages:
            parser.error(f"{path} has no usable meme snapshots; use --demo synthetic")
        return [ReplaySource(messages, speed=args.speed, label="demo")], "demo"
    return [
        DatabaseSource(data_dir / PAPER_DATABASE, source="paper"),
        DatabaseSource(data_dir / MEMECOIN_DATABASE, source="memecoin"),
    ], "live"


def run_web(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    try:
        config = load_config(args.config)
    except ValueError as exc:
        parser.error(str(exc))
    data_dir = args.data_dir if args.data_dir is not None else config.data_dir
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    warning = exposure_warning(args.host)
    if warning:
        print(warning, file=sys.stderr)
    sources, mode = build_sources(parser, args, data_dir)
    server = WebServer(
        sources, mode=mode, static_dir=args.static_dir if args.static_dir is not None else STATIC_DIR,
        poll_interval=args.poll_interval,
    )

    async def main() -> None:
        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signal_number in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signal_number, stop_event.set)
            except (NotImplementedError, ValueError):
                pass
        await server.run(args.host, args.port, stop_event, allowed_origins=args.allow_origin)

    asyncio.run(main())
