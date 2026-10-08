"""Command-line interface for paper collection and analysis workflows."""

import argparse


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
    commands.add_parser("record", help="record public market data and paper activity")
    replay = commands.add_parser("replay", help="replay a recorded time range")
    replay.add_argument("--from", dest="start", required=True, help="range start (ISO-8601)")
    replay.add_argument("--to", dest="end", required=True, help="range end (ISO-8601)")
    replay.add_argument("--speed", type=_non_negative_float, default=0, help="playback multiplier; 0 is instantaneous")
    report = commands.add_parser("report", help="summarize a paper run")
    report.add_argument("--run-id", required=True)
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    service = {"record": "recording", "replay": "replay", "report": "report"}[args.command]
    parser.error(f"{service} service is not implemented")
