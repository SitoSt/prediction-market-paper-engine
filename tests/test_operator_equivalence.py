"""Live = replay = restart, through the REAL feed with fake providers (spec §11: same observations, same operations).

Three pools of three universe mints: poolA oscillates (entries and plan exits), poolB vanishes and the second source
says dead (total loss), poolC vanishes while the second source is down (indeterminate, then the unverified close).
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, dex_item
from operator_helpers import REF, make_strategies, op_settings
from test_feed import Clock
from test_feed_storage import ev

from prediction_engine.memecoin.feed import Feed
from prediction_engine.memecoin.feed_storage import FeedRepository
from prediction_engine.memecoin.operator_run import (
    replay_range,
    replay_run,
    resume_run,
    start_run,
)
from prediction_engine.memecoin.operator_storage import OperatorStore, ReplayDivergence
from prediction_engine.memecoin.secondary import SecondaryResult, SecondaryStatus
from prediction_engine.memecoin.watch import WSOL
from prediction_engine.storage import Database

PINS = {"mintA": "poolA", "mintB": "poolB", "mintC": "poolC"}
WAVE = ("1.00", "0.94", "0.96", "1.02", "1.10", "1.12", "0.97", "0.93", "0.99", "1.05")
HOURS = 6


def price(pool, t):
    """Price of `pool` t seconds after NOW; None = DexScreener does not return it."""
    slot = int(t // 300)
    if pool == "poolA":
        return WAVE[slot % len(WAVE)]
    vanish = 2 * 3600 if pool == "poolB" else 3 * 3600
    if t >= vanish:
        return None
    return "1.00" if slot < 3 else "0.94"                   # a single crossing, then flat: the position stays open


class Market:
    def __init__(self, clock):
        self.clock = clock

    async def pairs(self, addresses):
        t = (self.clock.now - NOW).total_seconds()
        items = []
        for address in addresses:
            if address == REF:
                items.append(dex_item(REF, base=WSOL, price="150"))
            else:
                value = price(address, t)
                if value is not None:
                    mint = next(m for m, p in PINS.items() if p == address)
                    items.append(dex_item(address, base=mint, price=value))
        return items


class Gecko:
    async def check_pools(self, addresses):
        status = {"poolB": SecondaryStatus.DEAD, "poolC": SecondaryStatus.UNAVAILABLE}
        return {a: SecondaryResult(status.get(a, SecondaryStatus.ALIVE)) for a in addresses}


def recording(path):
    database = Database.open(path)
    repo = FeedRepository(database)
    repo.save_photo(NOW - timedelta(hours=1), [ev(mint, True) for mint in PINS], {}, {})
    for mint, pool in PINS.items():
        repo.pin(mint, "solana", pool, 1, NOW - timedelta(hours=1))
    return database


def live_feed(database, operator, clock):
    on_snapshot, on_verification, on_batch_end = operator.feed_callbacks()
    feed = Feed(op_settings(), dex=Market(clock), gecko=Gecko(), jupiter=None, database=database,
                open_positions=operator.open_positions, on_snapshot=on_snapshot, on_verification=on_verification,
                on_batch_end=on_batch_end, clock=clock)
    feed.sol_usd = operator.sol_usd                     # ONE tracker: replayed history continues live
    feed.use_universe(PINS)
    return feed


async def run_until(feed, clock, end):
    while clock.now < end:
        wait = await feed.step()
        clock.advance(max(wait, 1.0))


def outputs(database, run_id):
    store = OperatorStore(database)
    trades = [t.model_dump() for t in store.trades(run_id)]
    signals = [{k: v for k, v in row.items() if k != "run_id"} for row in store.signals(run_id)]
    portfolios = [{k: v for k, v in row.items() if k != "updated_at"} for row in store.portfolios(run_id)]
    return trades, signals, portfolios, store.positions(run_id)


@pytest.mark.asyncio
async def test_a_live_run_and_its_replay_give_the_same_operations(tmp_path):
    settings = op_settings()
    database = recording(tmp_path / "live.db")
    clock = Clock()
    operator = start_run(settings, database, now=clock.now, run_id="op", make_strategies=make_strategies)
    feed = live_feed(database, operator, clock)
    await run_until(feed, clock, NOW + timedelta(hours=HOURS))
    live = outputs(database, "op")
    reasons = {t["reason"] for t in live[0]}
    assert {"cheap", "dead_confirmed", "unverified_close"} <= reasons             # every path was exercised
    assert any(t["side"] == "sell" and t["status"] == "filled" and t["pool_address"] == "poolA" for t in live[0])
    assert {"filled", "position_open"} <= {s["outcome"] for s in live[1]}
    target = Database.open(tmp_path / "replay.db")
    replay_run(settings, database, target, run_id="op", make_strategies=make_strategies)
    assert outputs(target, "op") == live


@pytest.mark.asyncio
async def test_a_restart_rebuilds_the_run_from_its_rows_and_loses_nothing(tmp_path):
    settings = op_settings()
    database = recording(tmp_path / "live.db")
    clock = Clock()
    operator = start_run(settings, database, now=clock.now, run_id="op", make_strategies=make_strategies)
    await run_until(live_feed(database, operator, clock), clock, NOW + timedelta(hours=2, minutes=30))
    before = outputs(database, "op")
    held = operator.open_positions()
    assert held                                                                  # crash with open positions
    restarted = resume_run(settings, database, run_id="op", make_strategies=make_strategies)
    assert restarted.open_positions() == held and outputs(database, "op") == before
    clock.advance(600)                                                           # the process was down 10 min
    await run_until(live_feed(database, restarted, clock), clock, NOW + timedelta(hours=HOURS))
    target = Database.open(tmp_path / "replay.db")
    replay_run(settings, database, target, run_id="op", make_strategies=make_strategies)
    assert outputs(target, "op") == outputs(database, "op")
    assert {"dead_confirmed", "unverified_close"} <= {t.reason for t in OperatorStore(database).trades("op")}


@pytest.mark.asyncio
async def test_resume_refuses_changed_settings_and_a_rewritten_history(tmp_path):
    settings = op_settings()
    database = recording(tmp_path / "live.db")
    clock = Clock()
    operator = start_run(settings, database, now=clock.now, run_id="op", make_strategies=make_strategies)
    await run_until(live_feed(database, operator, clock), clock, NOW + timedelta(hours=1))
    with pytest.raises(ValueError, match="settings changed"):
        resume_run(op_settings(unverified_surcharge=0.5), database, run_id="op", make_strategies=make_strategies)
    database.connection.execute("UPDATE operator_trades SET sol_usd = '1' WHERE row_id = 1")
    with pytest.raises(ReplayDivergence):
        resume_run(settings, database, run_id="op", make_strategies=make_strategies)


@pytest.mark.asyncio
async def test_a_range_replay_primes_from_the_preload_start(tmp_path):
    settings = op_settings()
    database = recording(tmp_path / "live.db")
    clock = Clock()
    operator = start_run(settings, database, now=clock.now, run_id="op", make_strategies=make_strategies)
    await run_until(live_feed(database, operator, clock), clock, NOW + timedelta(hours=2))
    target = Database.open(tmp_path / "range.db")
    replayed = replay_range(settings, database, target, run_id="r", start=NOW + timedelta(hours=1),
                            end=NOW + timedelta(hours=2), make_strategies=make_strategies)
    cheap = replayed.strategies["cheap"]
    assert cheap.grid.get("mintA", cheap.grid._last["mintA"]) is not None       # primed history before the range
    assert all(row["decided_at"] >= (NOW + timedelta(hours=1)).isoformat() for row in OperatorStore(target).signals("r"))
    assert replayed.engines["no_trade"].cash_sol == Decimal("0.2")


def close(database, run_id, at):
    store = OperatorStore(database)
    with store.transaction():
        store.close_run(run_id, at, "stopped", "signal", last_snapshot_id=store.latest_snapshot_id())


@pytest.mark.asyncio
async def test_a_stopped_run_replays_only_its_own_rows_and_refuses_to_resume_over_foreign_ones(tmp_path):
    settings = op_settings()
    database = recording(tmp_path / "live.db")
    clock = Clock()
    operator = start_run(settings, database, now=clock.now, run_id="a", make_strategies=make_strategies)
    await run_until(live_feed(database, operator, clock), clock, NOW + timedelta(hours=2))
    close(database, "a", clock.now)
    own = outputs(database, "a")
    clock.advance(600)
    plain = Feed(settings, dex=Market(clock), gecko=Gecko(), jupiter=None, database=database, clock=clock)
    plain.use_universe(PINS)                                     # the plain `feed` keeps recording into the same db
    await run_until(plain, clock, NOW + timedelta(hours=4))
    target = Database.open(tmp_path / "replay.db")
    replay_run(settings, database, target, run_id="a", make_strategies=make_strategies)
    assert outputs(target, "a") == own
    with pytest.raises(ValueError, match="another writer"):
        resume_run(settings, database, run_id="a", make_strategies=make_strategies)


@pytest.mark.asyncio
async def test_a_crashed_run_ends_where_the_next_run_starts(tmp_path):
    settings = op_settings()
    database = recording(tmp_path / "live.db")
    clock = Clock()
    first = start_run(settings, database, now=clock.now, run_id="a", make_strategies=make_strategies)
    await run_until(live_feed(database, first, clock), clock, NOW + timedelta(hours=2))
    own = outputs(database, "a")                                 # crash: never closed
    clock.advance(600)
    second = start_run(settings, database, now=clock.now, run_id="b", make_strategies=make_strategies)
    await run_until(live_feed(database, second, clock), clock, NOW + timedelta(hours=4))
    target = Database.open(tmp_path / "replay.db")
    replay_run(settings, database, target, run_id="a", make_strategies=make_strategies)
    assert outputs(target, "a") == own
    with pytest.raises(ValueError, match="another writer"):
        resume_run(settings, database, run_id="a", make_strategies=make_strategies)


@pytest.mark.asyncio
async def test_a_stopped_run_resumes_when_nothing_was_written_after_it(tmp_path):
    settings = op_settings()
    database = recording(tmp_path / "live.db")
    clock = Clock()
    operator = start_run(settings, database, now=clock.now, run_id="a", make_strategies=make_strategies)
    await run_until(live_feed(database, operator, clock), clock, NOW + timedelta(hours=1))
    close(database, "a", clock.now)
    resume_run(settings, database, run_id="a", make_strategies=make_strategies)
    run = OperatorStore(database).run("a")
    assert run.status == "running" and run.last_snapshot_id is None          # open again: its rows go on
