import json
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, dex_item, make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.feed import Feed
from prediction_engine.memecoin.feed_storage import FeedRepository
from prediction_engine.memecoin.http import RateLimitedError
from prediction_engine.memecoin.secondary import SecondaryResult, SecondaryStatus
from prediction_engine.memecoin.verification import VerifyState
from prediction_engine.memecoin.watch import WSOL
from prediction_engine.storage import Database

REF = MemecoinSettings().reference_sol_pool
POOL_A = ("solana", "poolA")
HELD = ("solana", "held")
DEAD = SecondaryResult(SecondaryStatus.DEAD)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class FakeDex:
    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    async def pairs(self, addresses):
        self.requests.append(list(addresses))
        response = self.script.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeGecko:
    def __init__(self, results=()):
        self.results = list(results)
        self.calls = []

    async def check_pool(self, pool):
        self.calls.append(pool)
        return self.results.pop(0)


def ref_item(price="100"):
    return dex_item(REF, base=WSOL, price=price)


def make_feed(tmp_path, *, dex_script, open_pools=lambda: set(), gecko=None, universe=True, db=None, clock=None):
    database = db or Database.open(tmp_path / "m.db")
    clock = clock or Clock()
    snaps, verifications = [], []
    feed = Feed(MemecoinSettings(), dex=FakeDex(dex_script), gecko=gecko or FakeGecko(), jupiter=None, database=database,
                open_positions=open_pools, on_snapshot=snaps.append,
                on_verification=lambda key, state: verifications.append((key, state)), clock=clock)
    if universe:
        feed.use_universe({"mintA": "poolA"})
    feed.verifications = verifications
    return feed, database, snaps, clock


def rows(database):
    return [(r["pool_address"], r["source"], json.loads(r["raw_json"]))
            for r in database.connection.execute("SELECT * FROM meme_snapshots ORDER BY snapshot_id")]


@pytest.mark.asyncio
async def test_raw_is_recorded_before_anything_else_and_valid_snapshots_are_emitted(tmp_path):
    item_a = dex_item("poolA", base="mintA")
    feed, db, snaps, _ = make_feed(tmp_path, dex_script=[[item_a, ref_item()]])
    assert await feed.step() == 0.0
    stored = rows(db)
    assert [(p, s) for p, s, _ in stored] == [("poolA", "dexscreener"), (REF, "dexscreener")]
    assert stored[0][2] == item_a
    assert [s.token_address for s in snaps] == ["mintA"]
    assert feed.sol_usd(make_snapshot(at=0)) == Decimal(100)
    assert feed._dex.requests == [["poolA", REF]]
    assert feed.scheduler.watch(POOL_A).consecutive_misses == 0
    assert feed.scheduler.watch(POOL_A).last_seen == NOW


@pytest.mark.asyncio
async def test_an_item_with_null_price_is_recorded_but_not_seen_and_counts_as_a_miss(tmp_path):
    feed, db, snaps, _ = make_feed(tmp_path, dex_script=[[dex_item("poolA", base="mintA", price=None), ref_item()]])
    await feed.step()
    assert feed.stats["unusable_item"] == 1 and snaps == []
    assert feed.scheduler.watch(POOL_A).consecutive_misses == 1
    assert [p for p, _, _ in rows(db)] == ["poolA", REF]


@pytest.mark.asyncio
async def test_a_snapshot_whose_base_token_is_not_the_pinned_mint_is_dropped_but_recorded(tmp_path):
    feed, db, snaps, _ = make_feed(tmp_path, dex_script=[[dex_item("poolA", base=WSOL), ref_item()]])
    await feed.step()
    assert feed.stats["orientation_mismatch"] == 1 and snaps == []
    assert feed.scheduler.watch(POOL_A).consecutive_misses == 1
    assert [p for p, _, _ in rows(db)] == ["poolA", REF]


@pytest.mark.asyncio
async def test_each_step_makes_one_dex_call_and_respects_the_budget(tmp_path):
    feed, _, _, clock = make_feed(tmp_path, dex_script=[[dex_item("poolA", base="mintA"), ref_item()], [ref_item()]])
    await feed.step()
    wait = await feed.step()
    assert wait == pytest.approx(1.0) and len(feed._dex.requests) == 1
    clock.advance(1)
    assert await feed.step() == 2.0                   # budget free, but poolA is inside its sweep interval: idle
    assert len(feed._dex.requests) == 1


@pytest.mark.asyncio
async def test_429_charges_no_misses_and_starts_the_cooldown(tmp_path):
    feed, db, _, _ = make_feed(tmp_path, dex_script=[RateLimitedError(0)])
    assert await feed.step() == 0.0
    assert feed.stats["rate_limited"] == 1
    watch = feed.scheduler.watch(POOL_A)
    assert watch.consecutive_misses == 0 and watch.last_attempt is None
    assert await feed.step() == pytest.approx(60.0)
    assert len(feed._dex.requests) == 1 and rows(db) == []


@pytest.mark.asyncio
async def test_an_outage_charges_no_misses(tmp_path):
    feed, _, _, _ = make_feed(tmp_path, dex_script=[OSError("down")])
    await feed.step()
    assert feed.stats["errors"] == 1
    watch = feed.scheduler.watch(POOL_A)
    assert watch.consecutive_misses == 0 and watch.last_attempt is None


@pytest.mark.asyncio
async def test_a_missing_pool_is_a_miss_only_when_the_reference_came_back_usable(tmp_path):
    feed, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]], universe=False, open_pools=lambda: {HELD})
    await feed.step()
    assert feed.scheduler.watch(HELD).consecutive_misses == 1 and feed.stats["feed_anomaly"] == 0

    for index, response in enumerate(([], [ref_item(price=None)])):
        feed, _, _, _ = make_feed(tmp_path / str(index), dex_script=[response], universe=False, open_pools=lambda: {HELD})
        await feed.step()
        assert feed.stats["feed_anomaly"] == 1
        assert feed.scheduler.watch(HELD).consecutive_misses == 0


@pytest.mark.asyncio
async def test_three_misses_start_verification_and_the_second_source_decides(tmp_path):
    gecko = FakeGecko([DEAD, DEAD])
    feed, _, _, clock = make_feed(tmp_path, dex_script=[[ref_item()]] * 4, universe=False,
                                  open_pools=lambda: {HELD}, gecko=gecko)
    for _ in range(3):
        await feed.step()
        clock.advance(31)
    watch = feed.scheduler.watch(HELD)
    assert watch.state is VerifyState.VERIFYING and gecko.calls == ["held"]
    clock.advance(1800)
    await feed.step()
    assert watch.state is VerifyState.DEAD_CONFIRMED and gecko.calls == ["held", "held"]
    assert feed.verifications == [(HELD, VerifyState.MISSING), (HELD, VerifyState.VERIFYING),
                                  (HELD, VerifyState.DEAD_CONFIRMED)]


@pytest.mark.asyncio
async def test_the_second_source_is_never_called_for_a_pool_that_is_not_under_verification(tmp_path):
    gecko = FakeGecko()
    feed, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]], universe=False, open_pools=lambda: {HELD}, gecko=gecko)
    await feed.step()                                  # one miss only: MISSING, not VERIFYING
    assert gecko.calls == []


@pytest.mark.asyncio
async def test_a_pool_that_reappears_returns_to_seen_and_is_emitted(tmp_path):
    item_a = dex_item("poolA", base="mintA")
    feed, _, snaps, clock = make_feed(tmp_path, dex_script=[[ref_item()], [item_a, ref_item()]])
    await feed.step()
    watch = feed.scheduler.watch(POOL_A)
    assert watch.state is VerifyState.MISSING
    clock.advance(301)
    await feed.step()
    assert watch.state is VerifyState.SEEN and watch.consecutive_misses == 0
    assert [s.pool_address for s in snaps] == ["poolA"]
    assert feed.verifications == [(POOL_A, VerifyState.MISSING), (POOL_A, VerifyState.SEEN)]


@pytest.mark.asyncio
async def test_open_positions_outside_the_universe_are_fetched_first(tmp_path):
    feed, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]], open_pools=lambda: {HELD})
    await feed.step()
    assert feed._dex.requests == [["held", "poolA", REF]]


@pytest.mark.asyncio
async def test_the_reference_pool_is_never_requested_twice_and_never_emitted(tmp_path):
    feed, _, snaps, _ = make_feed(tmp_path, dex_script=[[ref_item()]], universe=False, open_pools=lambda: {("solana", REF)})
    await feed.step()
    assert feed._dex.requests == [[REF]] and snaps == []


@pytest.mark.asyncio
async def test_junk_items_in_the_response_are_skipped(tmp_path):
    junk = [None, "x", 5, {"no": 1}, {"pairAddress": 7}, {"pairAddress": "unrequested"}]
    feed, db, snaps, _ = make_feed(tmp_path, dex_script=[[*junk, dex_item("poolA", base="mintA"), ref_item()]])
    assert await feed.step() == 0.0
    assert [p for p, _, _ in rows(db)] == ["poolA", REF] and len(snaps) == 1


@pytest.mark.asyncio
async def test_watch_state_is_persisted_after_each_batch(tmp_path):
    feed, db, _, clock = make_feed(tmp_path, dex_script=[[dex_item("poolA", base="mintA"), ref_item()]])
    await feed.step()
    stored = FeedRepository(db).load_watches()[POOL_A]
    assert stored.last_attempt == NOW and stored.last_seen == NOW and stored.mint == "mintA"
    clock.advance(10)
    second, _, _, _ = make_feed(tmp_path, dex_script=[], db=db, clock=clock)
    assert second.scheduler.watch(POOL_A).last_seen == NOW
    assert await second.step() == 2.0 and second._dex.requests == []


@pytest.mark.asyncio
async def test_a_failing_pairs_call_never_escapes_run(tmp_path):
    import asyncio

    feed, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]])
    stop, waits = asyncio.Event(), []

    async def wait(event, seconds):
        waits.append(seconds)
        event.set()

    async def boom():
        raise ValueError("bug")

    feed.step = boom
    await feed.run(stop, wait=wait)
    assert feed.stats["errors"] == 1 and waits == [5]


def test_watch_round_trip_keeps_every_field(tmp_path):
    from prediction_engine.memecoin.verification import PoolWatch

    repo = FeedRepository(Database.open(tmp_path / "m.db"))
    watch = PoolWatch("solana", "p", mint="m", last_attempt=NOW, last_seen=NOW, consecutive_misses=4,
                      state=VerifyState.INDETERMINATE, verify_started=NOW, dead_since=NOW, last_secondary=NOW,
                      last_secondary_status=SecondaryStatus.UNAVAILABLE, secondary_checks=3)
    repo.save_watch(watch)
    assert repo.load_watches() == {("solana", "p"): watch}
    bare = PoolWatch("solana", "q")
    repo.save_watch(bare)
    assert repo.load_watches()[("solana", "q")] == bare
