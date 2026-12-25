"""`prediction-engine memecoin ...` commands: collect, replay, report, compare, feed, universe-photo, operate,
operate-replay, operator-status, evaluate."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sqlite3
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from prediction_engine.config import load_config
from prediction_engine.envfile import load_env_file
from prediction_engine.service import configure_logging
from prediction_engine.storage import Database

from .collector import Collector
from .dexscreener import DexScreenerClient
from .edge.reconcile import RunNotFound
from .feed import CallbackFatal, Feed
from .feed_storage import FeedRepository
from .gecko import CoinGeckoClient, DailyCallCounter, MonthlyCallCounter
from .http import HttpxJsonClient
from .jupiter import JupiterClient
from .operator import OperatorFault
from .operator_report import build_operator_status
from .operator_run import new_run_id, replay_range, replay_run, resume_run, start_run
from .operator_storage import OperatorStore, ReplayDivergence
from .replay import run_in_memory, run_replay, settings_fingerprint
from .reports import build_meme_report, rug_sensitivity, summarize_trades
from .storage import SnapshotRepository
from .strategies import STRATEGY_NAMES
from .watch import RateBudget, RateGate

MEME_DATABASE_NAME = "memecoin.db"
PHOTO_DRAIN_LIMIT_SECONDS = 20 * 60
HEARTBEAT_SECONDS = 60.0


def add_memecoin_parser(commands) -> None:
    memecoin = commands.add_parser("memecoin", help="meme coin pool research (paper only)")
    sub = memecoin.add_subparsers(dest="memecoin_command", required=True)

    def common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--config", type=Path, default=None, help="path to a TOML configuration file")
        parser.add_argument("--data-dir", type=Path, default=None, help="directory holding memecoin.db and replay databases")

    def env_file(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--env-file", type=Path, default=Path(".env"), help="file with JUPITER_API_KEY / COINGECKO_DEMO_API_KEY")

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

    feed = sub.add_parser("feed", help="operator v2 feed: watch the universe under a request budget (long running)")
    common(feed)
    env_file(feed)
    feed.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))

    photo = sub.add_parser("universe-photo", help="take one universe photo, pin its tokens and print a JSON summary")
    common(photo)
    env_file(photo)

    operate = sub.add_parser("operate", help="operator v2: feed + strategies + engine v2, paper only (long running, server)")
    common(operate)
    env_file(operate)
    operate.add_argument("--resume", default=None, metavar="RUN_ID", help="continue a recorded run (rebuilt from its rows)")
    operate.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))

    operate_replay = sub.add_parser("operate-replay", help="re-run a recorded operator run, or a time range, into a new database")
    common(operate_replay)
    operate_replay.add_argument("--run-id", default=None, help="recorded operator run to re-run exactly")
    operate_replay.add_argument("--from", dest="start", default=None, help="range start (ISO-8601 with timezone)")
    operate_replay.add_argument("--to", dest="end", default=None, help="range end (ISO-8601 with timezone)")

    status = sub.add_parser("operator-status", help="read-only status of an operator run (JSON)")
    common(status)
    status.add_argument("--run-id", default=None, help="defaults to the latest run")
    status.add_argument("--db", type=Path, default=None, help="database to read (defaults to DATA_DIR/memecoin.db)")

    evaluate = sub.add_parser(
        "evaluate", help="offline evaluation of the v2 signals against matched shadows, over a .backup copy (v2 preregistration)")
    common(evaluate)
    evaluate.add_argument("--stage", required=True, choices=("check", "open"),
                          help="check: weekly blind review, no signal returns; open: the single opening a check ordered")
    evaluate.add_argument("--backup", type=Path, required=True, help="finished .backup copy of memecoin.db (never the live file)")
    evaluate.add_argument("--from", dest="start", required=True, help="the cut (ISO-8601 with timezone)")
    evaluate.add_argument("--to", dest="end", required=True, help="date of the review (ISO-8601 with timezone); also the end of data")
    evaluate.add_argument("--run-id", required=True, help="operator run to reconcile the signals with")
    evaluate.add_argument("--check", type=Path, default=None, help="blind_check.json that ordered the opening (stage open)")
    evaluate.add_argument("--scratch", type=Path, default=None, help="scratch directory (defaults to OUT/scratch)")
    evaluate.add_argument("--out", type=Path, required=True, help="directory for the documents of the stage")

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
    if command in ("feed", "universe-photo", "operate"):
        load_env_file(args.env_file)                         # before _load: load_config reads the environment
    settings, data_dir = _load(parser, args)
    if command == "collect":
        _collect(settings, data_dir, args.log_level)
    elif command == "feed":
        _feed(settings, data_dir, args.log_level)
    elif command == "universe-photo":
        _universe_photo(settings, data_dir)
    elif command == "operate":
        _operate(parser, settings, data_dir, args)
    elif command == "operate-replay":
        _operate_replay(parser, settings, data_dir, args, _parse_instant)
    elif command == "operator-status":
        _operator_status(parser, data_dir, args)
    elif command == "replay":
        start, end = _parse_instant(parser, "--from", args.start), _parse_instant(parser, "--to", args.end)
        _replay(parser, settings, data_dir, args, start, end)
    elif command == "report":
        _report(parser, settings, data_dir, args, _parse_instant)
    elif command == "compare":
        start, end = _parse_instant(parser, "--from", args.start), _parse_instant(parser, "--to", args.end)
        _compare(parser, settings, data_dir, args, start, end)
    elif command == "evaluate":
        _evaluate(parser, settings, data_dir, args, _parse_instant)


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


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _make_dex_http() -> HttpxJsonClient:
    return HttpxJsonClient(min_interval_seconds=0.5)


def _make_jupiter_http() -> HttpxJsonClient:
    return HttpxJsonClient(min_interval_seconds=1.1, timeout=60)


def _make_gecko_http() -> HttpxJsonClient:
    return HttpxJsonClient(min_interval_seconds=1)


def _build_feed(settings, database: Database, *, open_positions=lambda: set(), on_snapshot=None,
                on_verification=None, on_batch_end=None) -> tuple[Feed, list, MonthlyCallCounter]:
    """The real clients and the Feed. The DexScreener gate and the feed share ONE budget (see RateGate / Feed._fetch)."""
    budget = RateBudget(settings.dex_requests_per_minute, settings.rate_limit_cooldown_seconds)
    clients = [_make_dex_http(), _make_jupiter_http(), _make_gecko_http()]
    dex_http, jupiter_http, gecko_http = clients
    repo = FeedRepository(database)
    counter = MonthlyCallCounter(repo, settings.secondary_monthly_call_cap)
    daily = DailyCallCounter(repo, settings.secondary_daily_call_cap)
    clock = _utcnow
    feed = Feed(
        settings, dex=DexScreenerClient(RateGate(dex_http, budget, clock)),
        gecko=CoinGeckoClient(gecko_http, settings.coingecko_demo_api_key, counter,
                              dead_liquidity_usd=settings.dead_liquidity_usd, daily_counter=daily),
        jupiter=JupiterClient(jupiter_http, settings.jupiter_api_key), database=database,
        open_positions=open_positions, on_snapshot=on_snapshot, on_verification=on_verification,
        on_batch_end=on_batch_end, budget=budget,
    )
    return feed, clients, counter


async def _close_all(clients: list) -> None:
    for client in clients:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001, S110 - closing is best effort; the original outcome matters more
            pass


def _feed(settings, data_dir: Path, log_level: str) -> None:
    configure_logging(log_level)
    logger = logging.getLogger("prediction_engine.memecoin")
    database = Database.open(data_dir / MEME_DATABASE_NAME)
    feed, clients, _ = _build_feed(settings, database)

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for number in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(number, stop.set)
            except (NotImplementedError, ValueError):
                pass
        try:
            feed.start()
            await feed.run(stop)
        finally:
            await _close_all(clients)

    try:
        asyncio.run(main())
    except sqlite3.Error as error:
        logger.error("event=memecoin_feed_failed error_type=%s", type(error).__name__)
        raise
    finally:
        logger.info("event=memecoin_feed_exit stats=%s", dict(feed.stats))
        database.close()


async def _heartbeat(store: OperatorStore, run_id: str, stop: asyncio.Event) -> None:
    """Wall-clock liveness for the status report and future alerts; independent of market events."""
    while not stop.is_set():
        with store.transaction():
            store.heartbeat(run_id, _utcnow())
        try:
            await asyncio.wait_for(stop.wait(), timeout=HEARTBEAT_SECONDS)
        except TimeoutError:
            pass


def _operate(parser, settings, data_dir: Path, args) -> None:
    if settings.v2_null_seed is None:
        parser.error("memecoin operate needs v2_null_seed in the configuration (fixed in the v2 preregistration commit)")
    configure_logging(args.log_level)
    logger = logging.getLogger("prediction_engine.memecoin")
    database = Database.open(data_dir / MEME_DATABASE_NAME)
    store = OperatorStore(database)
    try:
        if args.resume:
            operator = resume_run(settings, database, run_id=args.resume, clock=_utcnow)
        else:
            operator = start_run(settings, database, now=_utcnow(), clock=_utcnow)
    except ValueError as exc:
        database.close()
        parser.error(str(exc))
    except (ReplayDivergence, OperatorFault) as exc:      # the recorded run no longer replays: not a usage error
        database.close()
        logger.error("event=memecoin_operate_resume_failed error_type=%s", type(exc).__name__)
        parser.exit(1, f"{parser.prog}: error: {type(exc).__name__}: {exc}\n")
    on_snapshot, on_verification, on_batch_end = operator.feed_callbacks()
    feed, clients, _ = _build_feed(settings, database, open_positions=operator.open_positions,
                                   on_snapshot=on_snapshot, on_verification=on_verification,
                                   on_batch_end=on_batch_end)
    feed.sol_usd = operator.sol_usd                         # one tracker: the replayed history continues live
    logger.info("event=memecoin_operate_start run_id=%s resumed=%s", operator.run_id, bool(args.resume))
    outcome = {"status": "stopped", "reason": "signal"}

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for number in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(number, stop.set)
            except (NotImplementedError, ValueError):
                pass
        beat = asyncio.create_task(_heartbeat(store, operator.run_id, stop))
        # a heartbeat that dies (a storage error) stops the feed; `await beat` below re-raises it: the run fails
        beat.add_done_callback(lambda task: stop.set() if not task.cancelled() and task.exception() else None)
        try:
            feed.start()
            await feed.run(stop)
        finally:
            stop.set()
            await beat
            await _close_all(clients)

    try:
        asyncio.run(main())
    except (sqlite3.Error, CallbackFatal) as error:
        outcome = {"status": "failed", "reason": type(error).__name__}
        logger.error("event=memecoin_operate_failed run_id=%s error_type=%s", operator.run_id, type(error).__name__)
        raise
    finally:
        try:
            with store.transaction():
                store.close_run(operator.run_id, _utcnow(), outcome["status"], outcome["reason"],
                                last_snapshot_id=store.latest_snapshot_id())     # the feed has stopped writing
        except sqlite3.Error:
            logger.error("event=memecoin_operate_close_failed run_id=%s", operator.run_id)
        logger.info("event=memecoin_operate_exit run_id=%s stats=%s", operator.run_id, dict(feed.stats))
        database.close()


def _operate_replay(parser, settings, data_dir: Path, args, parse_instant) -> None:
    by_run = args.run_id is not None
    if by_run == (args.start is not None or args.end is not None) or (not by_run and None in (args.start, args.end)):
        parser.error("operate-replay needs either --run-id or both --from and --to")
    source = _open_source(parser, data_dir)
    try:
        if by_run:
            run_id = args.run_id
            target_path = data_dir / f"{run_id}-replay.db"
        else:
            start, end = parse_instant(parser, "--from", args.start), parse_instant(parser, "--to", args.end)
            if end < start:
                parser.error("--to must not be earlier than --from")
            run_id = new_run_id(settings, start).replace("operator-", "operator-replay-", 1)
            target_path = data_dir / f"{run_id}.db"
        if target_path.exists():
            parser.error(f"replay database already exists: {target_path}")
        target = Database.open(target_path)
        try:
            if by_run:
                replay_run(settings, source, target, run_id=run_id)
            else:
                replay_range(settings, source, target, run_id=run_id, start=start, end=end)
            payload = build_operator_status(target, run_id, _utcnow())
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            target.close()
    finally:
        source.connection.close()
    payload["database"] = str(target_path)
    print(json.dumps(payload, indent=2))


def _operator_status(parser, data_dir: Path, args) -> None:
    path = args.db if args.db is not None else data_dir / MEME_DATABASE_NAME
    try:
        database = Database.open_readonly(path)
    except (FileNotFoundError, RuntimeError) as exc:
        parser.error(str(exc))
    try:
        payload = build_operator_status(database, args.run_id, _utcnow())
    finally:
        database.connection.close()
    print(json.dumps(payload, indent=2))


def _unpinnable_reasons(database: Database, mints: list[str], pinned: set[str]) -> dict[str, int]:
    """Latest recorded reason per passed mint that has no pin; a mint never attempted (cap, outage) is `not_attempted`."""
    counts: Counter[str] = Counter()
    for mint in mints:
        if mint in pinned:
            continue
        row = database.connection.execute(
            "SELECT detail_json FROM universe_pin_events WHERE mint = ? AND event = 'unpinnable' ORDER BY event_id DESC LIMIT 1",
            (mint,)).fetchone()
        counts[json.loads(row["detail_json"]).get("reason", "unknown") if row else "not_attempted"] += 1
    return dict(sorted(counts.items()))


def _universe_photo(settings, data_dir: Path) -> None:
    database = Database.open(data_dir / MEME_DATABASE_NAME)
    feed, clients, counter = _build_feed(settings, database)
    result: dict = {}

    async def main() -> None:
        try:
            feed.start()
            photo_id = await feed.refresh_universe()
            if photo_id is None:
                result.update({"error": "universe_refresh_failed", "stats": dict(feed.stats)})
                return
            deadline = time.monotonic() + PHOTO_DRAIN_LIMIT_SECONDS
            while feed.pins_pending and time.monotonic() < deadline:
                wait = await feed.step()
                await asyncio.sleep(min(wait, 5.0))
            repo = FeedRepository(database)
            photo = repo.latest_photo()
            mints = repo.passed_mints(photo_id)
            pins = set(repo.pins())
            result.update({
                "photo_id": photo_id, "tokens_seen": photo.tokens_seen, "tokens_passed": photo.tokens_passed,
                "pinned": sum(1 for mint in mints if mint in pins),
                "unpinnable": _unpinnable_reasons(database, mints, pins),
                "gecko_calls_this_month": counter.used(datetime.now(UTC)),
            })
            if feed.pins_pending:
                result["warning"] = "pin queue not drained within the time limit"
        finally:
            await _close_all(clients)

    try:
        asyncio.run(main())
    finally:
        database.close()
    print(json.dumps(result, indent=2))
    if "error" in result:
        raise SystemExit(1)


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


def _evaluate(parser, settings, data_dir, args, parse_instant) -> None:
    """Offline evaluation in two stages. `check` writes the blind review and says whether the opening is due; `open`
    writes the report of that same copy, once. It never prints the verdict; it writes only into --out and --scratch,
    plus the mark of the single opening in the data directory. Every option that could change the result is fixed by the preregistration.
    Exit 1: the conciliation is not exact (documents written) or the original changed (none)."""
    from .edge.discard import MAX_WEEKS
    from .edge.report import (
        REGISTRY_FILE,
        OpeningRefused,
        begin_opening,
        build_check,
        build_report,
        load_check,
        verify_same_evaluation,
        write_check,
        write_outputs,
    )
    from .edge.run import (
        AccountingFault,
        EvalOptions,
        check_preregistered,
        check_settings,
        code_commit,
        run_evaluation,
    )
    from .edge.source import SourceChanged, SourceIsLive

    start, end = parse_instant(parser, "--from", args.start), parse_instant(parser, "--to", args.end)
    if end < start:
        parser.error("--to must not be earlier than --from")
    if end - start > timedelta(weeks=MAX_WEEKS):
        parser.error(f"--to is more than {MAX_WEEKS} weeks after --from: the window ends exactly at "
                     f"{(start + timedelta(weeks=MAX_WEEKS)).isoformat()}")
    if end > datetime.now(UTC):
        parser.error("--to is in the future: a review covers what has already been recorded")
    opening = args.stage == "open"
    if opening != (args.check is not None):
        parser.error("--check goes with --stage open, and only with it")
    commit = code_commit()
    try:
        check_settings(settings)
        check_preregistered(settings)
        ordered = load_check(args.check) if opening else None
    except ValueError as exc:
        parser.error(str(exc))
    if opening and (commit is None or commit.endswith("-dirty")):
        parser.error("the opening needs the exact commit of the check: run it from a git checkout without uncommitted changes")
    options = EvalOptions(start=start, end=end, seed=settings.v2_null_seed, run_id=args.run_id, code_commit=commit)
    scratch = args.scratch if args.scratch is not None else args.out / "scratch"
    try:
        evaluation = run_evaluation(settings, args.backup, scratch, options)
        if ordered is not None:
            verify_same_evaluation(ordered, evaluation, settings)
            begin_opening(data_dir / REGISTRY_FILE, ordered, args.out)
    except OpeningRefused as exc:
        parser.error(str(exc))
    except (FileNotFoundError, SourceIsLive, RunNotFound) as exc:
        parser.error(str(exc))
    except (SourceChanged, AccountingFault) as exc:
        parser.exit(1, f"{parser.prog}: error: {exc}\n")
    if ordered is None:
        check = build_check(evaluation, settings)
        check_path, _ = write_check(check, args.out)
        print(json.dumps({"check": str(check_path), "check_sha256": check.check_sha256, "open_now": check.open_now}, indent=2))
    else:
        report = build_report(evaluation, settings, check_sha256=str(ordered["check_sha256"]))
        report_path, _ = write_outputs(report, args.out)
        print(json.dumps({"report": str(report_path), "report_sha256": report.report_sha256}, indent=2))
    for warning in evaluation.reconciliation.warnings if evaluation.reconciliation is not None else ():
        print(f"{parser.prog}: warning: {warning}", file=sys.stderr)
    if evaluation.reconciliation is None or not evaluation.reconciliation.exact:
        parser.exit(1, f"{parser.prog}: error: the conciliation with run {args.run_id} is not exact (see the document)\n")
