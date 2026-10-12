import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

import pytest
from memecoin_helpers import NOW, dex_item, make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.feed import Feed
from prediction_engine.memecoin.feed_storage import FeedRepository
from prediction_engine.memecoin.gecko import CapReached, PoolChoice
from prediction_engine.memecoin.http import RateLimitedError
from prediction_engine.memecoin.secondary import SecondaryResult, SecondaryStatus
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.memecoin.universe import evaluate_token, rule_description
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
    def __init__(self, results=(), pools=None, top_error=None):
        self.results = list(results)
        self.calls = []
        self.pools = pools                      # mint -> pool address; None means "p" + mint tail
        self.top_error = top_error
        self.pool_calls = []
        self.batches = []

    async def top_pools(self, mints):
        self.pool_calls.append(list(mints))
        if self.top_error is not None:
            raise self.top_error
        found = {}
        for mint in mints:
            pool = self.pools.get(mint) if self.pools is not None else "p" + mint[1:]
            if pool is not None:
                found[mint] = PoolChoice(mint, pool, Decimal(100000), True)
        return found

    async def check_pools(self, addresses):
        self.batches.append(list(addresses))
        self.calls.extend(addresses)
        return {address: self.results.pop(0) for address in addresses}


def ref_item(price="100"):
    return dex_item(REF, base=WSOL, price=price)


class FakeJupiter:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    async def verified_tokens(self):
        self.calls += 1
        response = self.script.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_feed(tmp_path, *, dex_script, open_pools=lambda: set(), gecko=None, universe=True, db=None, clock=None,
              jupiter=None):
    database = db or Database.open(tmp_path / "m.db")
    clock = clock or Clock()
    snaps, verifications = [], []
    feed = Feed(MemecoinSettings(), dex=FakeDex(dex_script), gecko=gecko or FakeGecko(), jupiter=jupiter, database=database,
                open_positions=open_pools, on_snapshot=snaps.append,
                on_verification=lambda key, state, _at: verifications.append((key, state)), clock=clock)
    if universe:
        feed.use_universe({"mintA": "poolA"})
    feed.verifications = verifications
    return feed, database, snaps, clock


def rows(database, source="dexscreener"):
    return [(r["pool_address"], r["source"], json.loads(r["raw_json"]))
            for r in database.connection.execute("SELECT * FROM meme_snapshots WHERE source = ? ORDER BY snapshot_id", (source,))]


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
    second, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]], db=db, clock=clock)
    assert second.scheduler.watch(POOL_A).last_seen == NOW
    assert await second.step() == 0.0 and second._dex.requests == [[REF]]      # poolA is not due: only the reference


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


@pytest.mark.asyncio
async def test_a_storage_error_stops_the_feed_loudly(tmp_path, monkeypatch):
    import asyncio
    import sqlite3

    from prediction_engine.memecoin.storage import SnapshotRepository

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(SnapshotRepository, "append", broken)
    feed, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]])
    with pytest.raises(sqlite3.OperationalError):
        await feed.step()
    feed, _, _, _ = make_feed(tmp_path / "b", dex_script=[[ref_item()]])
    with pytest.raises(sqlite3.OperationalError):
        await feed.run(asyncio.Event(), wait=lambda e, s: asyncio.sleep(0))


@pytest.mark.asyncio
async def test_a_provider_outage_backs_off_five_seconds(tmp_path):
    feed, _, _, _ = make_feed(tmp_path, dex_script=[OSError("down")])
    assert await feed.step() == 5.0
    assert await feed.step() > 0 and len(feed._dex.requests) == 1


@pytest.mark.asyncio
async def test_restored_watches_outside_the_tracked_set_are_never_checked(tmp_path):
    from prediction_engine.memecoin.verification import PoolWatch

    db = Database.open(tmp_path / "m.db")
    FeedRepository(db).save_watch(PoolWatch("solana", "stale", state=VerifyState.VERIFYING, consecutive_misses=3,
                                            verify_started=NOW))
    gecko = FakeGecko()
    feed, _, _, _ = make_feed(tmp_path, dex_script=[[dex_item("poolA", base="mintA"), ref_item()]], gecko=gecko, db=db)
    await feed.step()
    assert gecko.calls == []


@pytest.mark.asyncio
async def test_a_failing_second_source_call_is_counted_and_retried_on_the_next_step(tmp_path):
    class Flaky(FakeGecko):
        async def check_pools(self, addresses):
            if not self.calls:
                self.calls.append("boom")
                raise ValueError("boom")
            return await super().check_pools(addresses)

    gecko = Flaky([DEAD, DEAD])
    feed, _, _, clock = make_feed(tmp_path, dex_script=[[ref_item()]] * 5, universe=False,
                                  open_pools=lambda: {HELD, ("solana", "held2")}, gecko=gecko)
    for _ in range(4):
        await feed.step()
        clock.advance(31)
    assert feed.stats["verify_errors"] == 1
    assert feed.scheduler.watch(("solana", "held2")).secondary_checks == 1       # the retry went through


@pytest.mark.asyncio
async def test_the_reference_pairs_watch_is_never_checked(tmp_path):
    from prediction_engine.memecoin.verification import PoolWatch

    db = Database.open(tmp_path / "m.db")
    FeedRepository(db).save_watch(PoolWatch("solana", REF, state=VerifyState.VERIFYING, verify_started=NOW))
    gecko = FakeGecko()
    feed, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]], universe=False,
                              open_pools=lambda: {("solana", REF)}, gecko=gecko, db=db)
    await feed.step()
    assert gecko.calls == []


@pytest.mark.asyncio
async def test_a_duplicate_pair_address_is_processed_once_but_recorded_twice(tmp_path):
    first, second = dex_item("poolA", base="mintA", price="0.5"), dex_item("poolA", base="mintA", price="0.9")
    feed, db, snaps, _ = make_feed(tmp_path, dex_script=[[first, second, ref_item()]])
    await feed.step()
    assert len(snaps) == 1 and snaps[0].price_usd == Decimal("0.5")
    assert [p for p, _, _ in rows(db)] == ["poolA", "poolA", REF]


def test_use_universe_sets_the_mint_on_the_watch(tmp_path):
    feed, _, _, _ = make_feed(tmp_path, dex_script=[])
    assert feed.scheduler.watch(POOL_A).mint == "mintA"


@pytest.mark.asyncio
async def test_a_non_sqlite_error_inside_the_step_is_still_swallowed(tmp_path):
    feed, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]], gecko=None)

    def bad(snapshot):
        raise ValueError("x")

    feed._on_snapshot = bad
    feed._dex.script = [[dex_item("poolA", base="mintA"), ref_item()]]
    assert await feed.step() == 0.0 and feed.stats["callback_errors"] == 1


# ---- universe refresh, pinning, restart and coverage (Task 10) ----

OLD = "2026-01-01T00:00:00Z"


def jup(mint, liquidity=500000, volume=400000, created=OLD):
    return {"id": mint, "symbol": mint.upper(), "liquidity": liquidity, "firstPool": {"createdAt": created},
            "stats24h": {"buyVolume": volume / 2, "sellVolume": volume / 2},
            "audit": {"mintAuthorityDisabled": True, "freezeAuthorityDisabled": True}, "tags": []}


def pin_rows(database):
    return {r["mint"]: r["pool_address"] for r in database.connection.execute("SELECT * FROM universe_pins")}


def seed_photo(database, taken_at, mints, pins, pinned_at=None):
    """A stored photo whose tokens all pass, plus pins mint -> pool (pinned at `pinned_at`, default the photo time)."""
    settings = MemecoinSettings()
    repo = FeedRepository(database)
    photo_id = repo.save_photo(taken_at, [evaluate_token(jup(m), taken_at, settings) for m in mints],
                               {m: jup(m) for m in mints}, rule_description(settings))
    for mint, pool in pins.items():
        repo.pin(mint, "solana", pool, photo_id, pinned_at or taken_at)
    return photo_id


async def settle(feed, clock, steps):
    """Run steps, moving the clock past the one-second dex budget between them."""
    for _ in range(steps):
        await feed.step()
        clock.advance(1)


@pytest.mark.asyncio
async def test_refresh_stores_the_photo_pins_new_tokens_and_updates_the_sweep(tmp_path):
    bad = jup("mintC", liquidity=10)
    jupiter = FakeJupiter([[None, "junk", jup("mintA"), jup("mintB"), bad]])
    gecko = FakeGecko(pools={"mintA": "poolA", "mintB": "poolB"})
    pin_items = [dex_item("poolA", base="mintA"), dex_item("poolB", base="mintB")]
    feed, db, _, clock = make_feed(tmp_path, universe=False, jupiter=jupiter, gecko=gecko,
                                   dex_script=[pin_items, [*pin_items, ref_item()]])
    feed.start()
    await settle(feed, clock, 2)
    photo = db.connection.execute("SELECT * FROM universe_photos").fetchall()
    assert len(photo) == 1 and (photo[0]["tokens_seen"], photo[0]["tokens_passed"]) == (3, 2)
    assert json.loads(photo[0]["rule_json"]) == rule_description(MemecoinSettings())
    assert db.connection.execute("SELECT COUNT(*) FROM universe_evaluations").fetchone()[0] == 3
    assert db.connection.execute("SELECT COUNT(*) FROM universe_raw").fetchone()[0] == 2
    assert pin_rows(db) == {"mintA": "poolA", "mintB": "poolB"}
    assert gecko.pool_calls == [["mintA", "mintB"]] and jupiter.calls == 1
    assert feed._dex.requests == [["poolA", "poolB"], ["poolA", "poolB", REF]]
    assert feed.scheduler.watch(POOL_A).mint == "mintA"


@pytest.mark.asyncio
async def test_a_jupiter_failure_keeps_the_old_universe_and_retries_later(tmp_path):
    jupiter = FakeJupiter([OSError("down"), [jup("mintA")]])
    feed, _, _, clock = make_feed(tmp_path, jupiter=jupiter, dex_script=[
        [dex_item("poolA", base="mintA"), ref_item()], [dex_item("poolA", base="mintA")]])
    feed.start()
    await feed.step()
    assert feed.stats["universe_errors"] == 1 and feed.stats["errors"] == 0
    assert feed._dex.requests == [["poolA", REF]]                  # the old universe is still swept
    clock.advance(299)
    await feed.step()
    assert jupiter.calls == 1                                      # not before five minutes
    clock.advance(2)
    await feed.step()
    assert jupiter.calls == 2 and feed.stats["universe_errors"] == 1


@pytest.mark.asyncio
async def test_a_malformed_jupiter_payload_is_counted_and_retried_in_five_minutes(tmp_path):
    jupiter = FakeJupiter([ValueError("unexpected Jupiter payload"), [jup("mintA")]])
    feed, db, _, clock = make_feed(tmp_path, universe=False, jupiter=jupiter, dex_script=[[ref_item()]],
                                   gecko=FakeGecko(pools={"mintA": "poolA"}))
    feed.start()
    assert await feed.step() == 0.0                                # nothing to sweep but the reference; loop keeps going
    assert feed.stats["universe_errors"] == 1 and feed.stats["errors"] == 0
    assert db.connection.execute("SELECT COUNT(*) FROM universe_photos").fetchone()[0] == 0
    clock.advance(301)
    feed._dex.script = [[dex_item("poolA", base="mintA")]]
    await feed.step()
    assert jupiter.calls == 2
    assert db.connection.execute("SELECT COUNT(*) FROM universe_photos").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_a_restart_does_not_retake_the_photo_early_and_reloads_pins(tmp_path):
    items = [dex_item("poolA", base="mintA"), dex_item("poolB", base="mintB")]
    first, db, _, clock = make_feed(tmp_path, universe=False, jupiter=FakeJupiter([[jup("mintA"), jup("mintB")]]),
                                    gecko=FakeGecko(pools={"mintA": "poolA", "mintB": "poolB"}),
                                    dex_script=[items, [*items, ref_item()]])
    first.start()
    await settle(first, clock, 2)
    clock.advance(3600)
    jupiter = FakeJupiter([])
    second, _, _, _ = make_feed(tmp_path, universe=False, jupiter=jupiter, db=db, clock=clock,
                                dex_script=[[*items, ref_item()]])
    second.start()
    await second.step()
    assert jupiter.calls == 0 and second.stats["universe_errors"] == 0
    assert second._dex.requests == [["poolA", "poolB", REF]]
    assert second.scheduler.watch(POOL_A).mint == "mintA"
    clock.advance(21600 - 3600 - 2)                                # now the photo is exactly one refresh period old
    second._jupiter = FakeJupiter([[jup("mintA")]])
    await second.step()
    assert second._jupiter.calls == 1


@pytest.mark.asyncio
async def test_a_restart_with_no_photo_refreshes_immediately(tmp_path):
    jupiter = FakeJupiter([[jup("mintA")]])
    feed, db, _, _ = make_feed(tmp_path, universe=False, jupiter=jupiter, dex_script=[[dex_item("poolA", base="mintA")]],
                               gecko=FakeGecko(pools={"mintA": "poolA"}))
    feed.start()
    await feed.step()
    assert jupiter.calls == 1 and FeedRepository(db).latest_photo().tokens_seen == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [[], [None, 5, "x"]], ids=["empty", "only_junk"])
async def test_an_empty_or_junk_jupiter_list_is_an_outage_not_a_photo(tmp_path, answer):
    db = Database.open(tmp_path / "m.db")
    clock = Clock()
    seed_photo(db, NOW - timedelta(hours=7), ["mintA"], {"mintA": "poolA"})       # refresh is due
    jupiter = FakeJupiter([answer, [jup("mintA")]])
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=jupiter,
                              gecko=FakeGecko(pools={"mintA": "poolA"}),
                              dex_script=[[dex_item("poolA", base="mintA"), ref_item()], [dex_item("poolA", base="mintA")]])
    feed.start()
    await feed.step()
    assert feed.stats["universe_errors"] == 1 and jupiter.calls == 1
    assert db.connection.execute("SELECT COUNT(*) FROM universe_photos").fetchone()[0] == 1     # nothing stored
    assert feed._dex.requests == [["poolA", REF]]                  # the old universe is still swept
    clock.advance(299)
    await feed.step()
    assert jupiter.calls == 1                                      # no tight loop
    clock.advance(2)
    await feed.step()
    assert jupiter.calls == 2 and db.connection.execute("SELECT COUNT(*) FROM universe_photos").fetchone()[0] == 2


@pytest.mark.asyncio
async def test_a_failure_after_the_fetch_while_saving_the_photo_is_counted_and_not_retaken_early(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("weird token")

    monkeypatch.setattr(FeedRepository, "save_photo", broken)
    jupiter = FakeJupiter([[jup("mintA")], [jup("mintA")]])
    feed, _, _, clock = make_feed(tmp_path, universe=False, jupiter=jupiter, dex_script=[[ref_item()]] * 3)
    feed.start()
    await feed.step()
    assert feed.stats["universe_errors"] == 1 and feed.stats["errors"] == 0
    clock.advance(299)
    await feed.step()
    assert jupiter.calls == 1
    clock.advance(2)
    await feed.step()
    assert jupiter.calls == 2 and feed.stats["universe_errors"] == 2


@pytest.mark.asyncio
async def test_a_departed_token_with_an_open_position_is_still_checked_for_orientation(tmp_path):
    feed, _, snaps, _ = make_feed(tmp_path, open_pools=lambda: {POOL_A},
                                  dex_script=[[dex_item("poolA", base=WSOL), ref_item()]])
    feed.use_universe({"mintB": "poolB"})                          # mintA left the list; its watch keeps the mint
    await feed.step()
    assert feed.stats["orientation_mismatch"] == 1 and snaps == []


@pytest.mark.asyncio
async def test_a_token_that_leaves_the_list_stays_watched_while_a_position_is_open(tmp_path):
    held = {"keys": set()}
    items = [dex_item("poolA", base="mintA"), dex_item("poolB", base="mintB")]
    gecko = FakeGecko(pools={"mintA": "poolA", "mintB": "poolB"})
    jupiter = FakeJupiter([[jup("mintA"), jup("mintB")], [jup("mintB")]])
    feed, db, _, clock = make_feed(
        tmp_path, universe=False, jupiter=jupiter, gecko=gecko, open_pools=lambda: set(held["keys"]),
        dex_script=[items, [*items, ref_item()], [*items, ref_item()], [dex_item("poolA", base="mintA"), ref_item()],
                    [dex_item("poolB", base="mintB"), ref_item()]])
    feed.start()
    await settle(feed, clock, 2)                                   # photo 1, pins, first sweep
    clock.advance(21600)
    held["keys"] = {POOL_A}
    await feed.step()                                              # photo 2 taken; the open position goes first
    assert jupiter.calls == 2 and feed._dex.requests[-1] == ["poolA", "poolB", REF]
    assert len(gecko.pool_calls) == 1                              # tier 0 beat the pending pin chunk
    clock.advance(1)
    await feed.step()                                              # now the pin chunk (mintB only) is resolved
    assert gecko.pool_calls[-1] == ["mintB"]
    assert pin_rows(db)["mintA"] == "poolA"                        # the pin outlives the photo
    clock.advance(30)
    await feed.step()
    assert feed._dex.requests[-1] == ["poolA", REF]                # open position stays tier 0, poolB not yet due
    held["keys"] = set()
    clock.advance(301)
    await feed.step()
    assert feed._dex.requests[-1] == ["poolB", REF]                # the departed token left the sweep


@pytest.mark.asyncio
async def test_unpinnable_tokens_are_left_out_of_the_sweep_and_recorded(tmp_path):
    jupiter = FakeJupiter([[jup("mintA"), jup("mintB")]])
    gecko = FakeGecko(pools={"mintA": "poolA", "mintB": None})
    feed, db, _, clock = make_feed(tmp_path, universe=False, jupiter=jupiter, gecko=gecko,
                                   dex_script=[[dex_item("poolA", base="mintA")], [dex_item("poolA", base="mintA"), ref_item()]])
    feed.start()
    await settle(feed, clock, 2)
    assert pin_rows(db) == {"mintA": "poolA"}
    events = [(r["mint"], r["event"], json.loads(r["detail_json"])) for r in
              db.connection.execute("SELECT * FROM universe_pin_events")]
    assert events == [("mintB", "unpinnable", {"reason": "no_top_pool"})]
    assert feed._dex.requests[-1] == ["poolA", REF]
    assert feed.stats["unpinnable"] == 1


@pytest.mark.asyncio
async def test_a_reached_monthly_cap_leaves_pins_for_the_next_photo(tmp_path):
    db = Database.open(tmp_path / "m.db")
    clock = Clock()
    seed_photo(db, NOW - timedelta(hours=7), ["mintA"], {"mintA": "poolA"})
    gecko = FakeGecko(top_error=CapReached("cap"))
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, gecko=gecko,
                              jupiter=FakeJupiter([[jup("mintA"), jup("mintB")]]),
                              dex_script=[[dex_item("poolA", base="mintA"), ref_item()]])
    feed.start()
    await settle(feed, clock, 3)
    assert feed.stats["pin_skipped_cap"] == 1 and feed.stats["pin_errors"] == 0
    assert gecko.pool_calls == [["mintA", "mintB"]]
    assert pin_rows(db) == {"mintA": "poolA"}
    assert feed._dex.requests == [["poolA", REF]]                  # the pinned pool keeps being swept, no pin dex call


@pytest.mark.asyncio
async def test_a_pin_chunk_that_fails_is_dropped_and_the_other_chunks_continue(tmp_path):
    mints = [f"m{i:02d}" for i in range(31)]
    gecko = FakeGecko()
    feed, db, _, clock = make_feed(
        tmp_path, universe=False, jupiter=FakeJupiter([[jup(m) for m in mints]]), gecko=gecko,
        dex_script=[OSError("down"), [dex_item("p30", base="m30")]])
    feed.start()
    assert await feed.step() == 5.0                                # refresh + the failing first chunk
    assert feed.stats["pin_errors"] == 1 and feed.stats["errors"] == 0
    clock.advance(5)
    await feed.step()                                              # the second chunk still resolves
    assert [len(c) for c in gecko.pool_calls] == [30, 1]
    assert pin_rows(db) == {"m30": "p30"}
    assert len(feed._dex.requests) == 2


@pytest.mark.asyncio
async def test_a_storage_error_during_the_refresh_propagates(tmp_path, monkeypatch):
    import sqlite3

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(FeedRepository, "save_photo", broken)
    feed, _, _, _ = make_feed(tmp_path, universe=False, jupiter=FakeJupiter([[jup("mintA")]]), dex_script=[])
    feed.start()
    with pytest.raises(sqlite3.OperationalError):
        await feed.step()


@pytest.mark.asyncio
async def test_coverage_row_is_written_once_at_the_day_rollover(tmp_path):
    db = Database.open(tmp_path / "m.db")
    clock = Clock()
    seed_photo(db, NOW, ["mintA"], {"mintA": "poolA"}, pinned_at=NOW - timedelta(days=5))
    snapshots = SnapshotRepository(db)
    day_start = datetime(2026, 10, 9, tzinfo=UTC)
    for index in range(144, 289):                                  # 12:00 until midnight, every five minutes
        snapshots.append("solana", "poolA", "dexscreener", day_start + timedelta(seconds=300 * index), {"i": index})
    snapshots.append("solana", "elsewhere", "dexscreener", day_start + timedelta(hours=13), {"x": 1})
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=FakeJupiter([]),
                              dex_script=[[dex_item("poolA", base="mintA"), ref_item()]] * 4)
    feed.start()
    await feed.step()
    assert db.connection.execute("SELECT COUNT(*) FROM feed_coverage").fetchone()[0] == 0
    clock.now = datetime(2026, 10, 10, 0, 0, 5, tzinfo=UTC)
    await feed.step()
    row = dict(db.connection.execute("SELECT * FROM feed_coverage").fetchone())
    assert (row["day"], row["expected"], row["covered"], row["pools"]) == ("2026-10-09", 288, 145, 1)
    computed = row["computed_at"]
    clock.advance(600)
    await feed.step()
    assert [dict(r) for r in db.connection.execute("SELECT * FROM feed_coverage")] == [row]
    assert computed == row["computed_at"]


def coverage_rows(db):
    return {r["day"]: (r["expected"], r["covered"], r["pools"]) for r in db.connection.execute("SELECT * FROM feed_coverage")}


@pytest.mark.asyncio
async def test_a_restart_never_overwrites_a_day_that_is_already_stored(tmp_path):
    db = Database.open(tmp_path / "m.db")
    clock = Clock()
    clock.now = datetime(2026, 10, 10, 0, 0, 5, tzinfo=UTC)
    seed_photo(db, NOW, ["mintA"], {"mintA": "poolA"})
    FeedRepository(db).save_coverage(date(2026, 10, 9), 288, 7, 1, NOW)
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=FakeJupiter([]),
                              dex_script=[[dex_item("poolA", base="mintA"), ref_item()]])
    feed.start()
    await feed.step()
    assert coverage_rows(db) == {"2026-10-09": (288, 7, 1)}


@pytest.mark.asyncio
async def test_a_restart_days_later_fills_every_down_day_and_a_second_start_adds_nothing(tmp_path):
    db = Database.open(tmp_path / "m.db")
    clock = Clock()
    seed_photo(db, datetime(2026, 10, 13, tzinfo=UTC), ["mintA"], {"mintA": "poolA"},
               pinned_at=datetime(2026, 10, 1, tzinfo=UTC))
    FeedRepository(db).save_coverage(date(2026, 10, 9), 288, 7, 1, NOW)
    snapshots = SnapshotRepository(db)
    day = datetime(2026, 10, 11, tzinfo=UTC)
    for index in range(288):                                       # day 11 fully observed; 10 and 12 only touch it at their edges
        snapshots.append("solana", "poolA", "dexscreener", day + timedelta(seconds=300 * index), {"i": index})
    clock.now = datetime(2026, 10, 13, 0, 0, 5, tzinfo=UTC)
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=FakeJupiter([]), dex_script=[])
    feed.start()
    assert coverage_rows(db) == {"2026-10-09": (288, 7, 1), "2026-10-10": (288, 1, 1),
                                 "2026-10-11": (288, 288, 1), "2026-10-12": (288, 1, 1)}
    again, _, _, _ = make_feed(tmp_path / "b", universe=False, db=db, clock=clock, jupiter=FakeJupiter([]), dex_script=[])
    again.start()
    assert len(coverage_rows(db)) == 4 and coverage_rows(db)["2026-10-10"] == (288, 1, 1)


# ---- CoinGecko budget protection (final review, group 1) ----

class FnDex:
    """DexScreener fake driven by a function of the requested addresses."""

    def __init__(self, fn):
        self.fn, self.requests = fn, []

    async def pairs(self, addresses):
        self.requests.append(list(addresses))
        return self.fn(addresses)


class CountingHttp:
    """CoinGecko http fake: every pool of every request is alive; records (time, step) of each call."""

    def __init__(self, clock):
        self.clock, self.calls = clock, []

    async def get_any(self, url, *, headers=None):
        pools = url.rsplit("/", 1)[1].split(",")
        self.calls.append((self.clock(), pools))
        return {"data": [{"id": f"solana_{p}", "attributes": {
            "address": p, "reserve_in_usd": "5000", "base_token_price_usd": "1"}} for p in pools]}


def real_gecko(db, clock, settings):
    from prediction_engine.memecoin.gecko import (
        CoinGeckoClient,
        DailyCallCounter,
        MonthlyCallCounter,
    )

    repo = FeedRepository(db)
    http = CountingHttp(clock)
    return CoinGeckoClient(http, None, MonthlyCallCounter(repo, settings.secondary_monthly_call_cap),
                           dead_liquidity_usd=settings.dead_liquidity_usd, clock=clock,
                           daily_counter=DailyCallCounter(repo, settings.secondary_daily_call_cap)), http


async def simulate(feed, clock, hours, http=None):
    end = clock.now + timedelta(hours=hours)
    worst = 0
    while clock.now < end:
        before = len(http.calls) if http else 0
        wait = await feed.step()
        if http:
            worst = max(worst, len(http.calls) - before)
        clock.advance(max(wait, 1.0))
    return worst


@pytest.mark.asyncio
async def test_all_due_pools_are_verified_in_one_batched_call_per_step(tmp_path):
    gecko = FakeGecko([DEAD] * 3)
    held = {("solana", "h1"), ("solana", "h2"), ("solana", "h3")}
    feed, _, _, clock = make_feed(tmp_path, dex_script=[[ref_item()]] * 3, universe=False,
                                  open_pools=lambda: held, gecko=gecko)
    for _ in range(3):
        await feed.step()
        clock.advance(31)
    assert gecko.batches == [["h1", "h2", "h3"]]


@pytest.mark.asyncio
async def test_a_step_sends_at_most_thirty_pools_oldest_check_first_and_the_rest_wait(tmp_path):
    from prediction_engine.memecoin.verification import PoolWatch

    db = Database.open(tmp_path / "m.db")
    repo = FeedRepository(db)
    pools = [f"q{i:02d}" for i in range(35)]
    for index, pool in enumerate(pools):
        repo.save_watch(PoolWatch("solana", pool, state=VerifyState.VERIFYING, consecutive_misses=3, verify_started=NOW,
                                  last_secondary=None if index >= 5 else NOW - timedelta(days=1), secondary_checks=1))
    gecko = FakeGecko([SecondaryResult(SecondaryStatus.ALIVE)] * 70)
    feed, _, _, _ = make_feed(tmp_path, dex_script=[[ref_item()]], universe=False,
                                  open_pools=lambda: {("solana", p) for p in pools}, gecko=gecko, db=db)
    await feed.step()
    assert len(gecko.batches) == 1 and len(gecko.batches[0]) == 30
    assert set(gecko.batches[0]) >= set(pools[5:])                  # never-checked pools go first, then the oldest checks


@pytest.mark.asyncio
async def test_every_verdict_round_is_recorded_as_a_verification_row(tmp_path):
    gecko = FakeGecko([SecondaryResult(SecondaryStatus.ALIVE, 5000.0, Decimal("1.5"))])
    feed, db, _, clock = make_feed(tmp_path, dex_script=[[ref_item()]] * 3, universe=False,
                                   open_pools=lambda: {HELD}, gecko=gecko)
    for _ in range(3):
        await feed.step()
        clock.advance(31)
    (pool, source, raw), = rows(db, "verification")
    assert (pool, source) == ("batch", "verification")
    assert raw == {"results": {"held": {"status": "alive", "liquidity_usd": 5000.0, "price_usd": "1.5",
                                        "state": "verifying"}}}


@pytest.mark.asyncio
async def test_three_pools_alive_in_gecko_but_never_seen_cost_one_call_per_round_not_per_pool(tmp_path):
    clock, db = Clock(), Database.open(tmp_path / "m.db")
    settings = MemecoinSettings()
    gecko, http = real_gecko(db, clock, settings)
    absent = {"p0", "p1", "p2"}

    def answer(addresses):
        return [ref_item() if a == REF else dex_item(a, base="m" + a[1:]) for a in addresses if a not in absent]

    feed = Feed(settings, dex=FnDex(answer), gecko=gecko, jupiter=None, database=db, clock=clock)
    feed.use_universe({f"m{i}": f"p{i}" for i in range(66)})
    worst = await simulate(feed, clock, 24, http)
    rounds = 6 + 86400 // 960                                       # 60, 120, 240, 480, then 960 s forever
    assert 0 < len(http.calls) <= rounds and len(http.calls) <= settings.secondary_daily_call_cap
    assert worst == 1 and all(len(pools) == 3 for _, pools in http.calls)


@pytest.mark.asyncio
async def test_a_partial_outage_of_66_pools_stays_inside_the_daily_cap_with_one_call_per_step(tmp_path):
    from collections import Counter as C

    clock, db = Clock(), Database.open(tmp_path / "m.db")
    settings = MemecoinSettings()
    gecko, http = real_gecko(db, clock, settings)
    feed = Feed(settings, dex=FnDex(lambda a: [ref_item()]), gecko=gecko, jupiter=None, database=db,
                clock=clock)
    feed.use_universe({f"m{i}": f"p{i}" for i in range(66)})
    worst = await simulate(feed, clock, 24, http)
    per_day = C(when.date() for when, _ in http.calls)
    assert http.calls and worst == 1
    assert max(per_day.values()) <= settings.secondary_daily_call_cap
    assert all(len(pools) <= 30 for _, pools in http.calls)


# ---- one failing batch must not starve the sweep; address validation (final review, group 2) ----

@pytest.mark.asyncio
async def test_a_poison_pool_cannot_starve_the_other_pools(tmp_path):
    clock, db = Clock(), Database.open(tmp_path / "m.db")

    def answer(addresses):
        if "bad" in addresses:
            raise ValueError("400 Bad Request")
        return [ref_item() if a == REF else dex_item(a, base="m" + a[1:]) for a in addresses]

    dex = FnDex(answer)
    stamps = []
    original = dex.pairs

    async def timed(addresses):
        stamps.append((clock.now, "bad" in addresses))
        return await original(addresses)

    dex.pairs = timed
    feed = Feed(MemecoinSettings(), dex=dex, gecko=FakeGecko(), jupiter=None, database=db, clock=clock)
    pins = {f"m{i}": f"p{i}" for i in range(40)}
    pins["mbad"] = "bad"
    feed.use_universe(pins)
    await simulate(feed, clock, 1)
    answered = {a for r in dex.requests if "bad" not in r for a in r} - {REF}
    assert answered == {f"p{i}" for i in range(40)}                    # every other pool was answered
    failed = [when for when, bad in stamps if bad]
    assert all((b - a).total_seconds() >= 5 for a, b in pairwise(failed))
    assert len(failed) <= 70 and len(dex.requests) < 150               # the poison pool is retried once a cooldown


@pytest.mark.asyncio
async def test_an_open_pool_whose_batch_failed_is_polled_again_without_the_pool_that_failed_with_it(tmp_path):
    def answer(addresses):
        if "bad" in addresses:
            raise ValueError("400")
        return [ref_item() if a == REF else dex_item(a, base="mheld") for a in addresses]

    clock, db = Clock(), Database.open(tmp_path / "m.db")
    dex = FnDex(answer)
    feed = Feed(MemecoinSettings(), dex=dex, gecko=FakeGecko(), jupiter=None, database=db, clock=clock,
                open_positions=lambda: {HELD})
    feed.use_universe({"mbad": "bad"})
    feed.scheduler.watch(HELD).mint = "mheld"
    await feed.step()
    assert dex.requests[0] == ["held", "bad", REF]
    clock.advance(5)
    await feed.step()
    assert dex.requests[1] == ["held", REF]


@pytest.mark.asyncio
@pytest.mark.strict_addresses
async def test_invalid_addresses_never_reach_a_dexscreener_url(tmp_path):
    good = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
    pool = "9wFFyRfZBsuAha4YcuxcXLKwMxJR43S7fPfQLusDBzvT"
    feed, _, _, _ = make_feed(tmp_path, universe=False, dex_script=[[]], open_pools=lambda: {("solana", "bad/../x")})
    feed.use_universe({"short": "nope", "mint": pool})
    await feed.step()
    assert feed._dex.requests == [[pool, good]]
    assert feed.stats["invalid_address"] == 2


# ---- Jupiter schema drift must not empty the universe (final review, group 3) ----

def seed_mixed_photo(database, taken_at, passing, failing, pins=None):
    """A stored photo: `passing` tokens pass the rule, `failing` tokens fail it (liquidity far too low)."""
    settings = MemecoinSettings()
    repo = FeedRepository(database)
    tokens = {m: jup(m) for m in passing} | {m: jup(m, liquidity=10) for m in failing}
    photo_id = repo.save_photo(taken_at, [evaluate_token(t, taken_at, settings) for t in tokens.values()],
                               {m: tokens[m] for m in passing}, rule_description(settings))
    for mint, pool in (pins or {}).items():
        repo.pin(mint, "solana", pool, photo_id, taken_at)
    return photo_id


def ten_mints():
    return [f"mint{i}" for i in range(10)]


def ten_pins():
    return {m: "p" + m[1:] for m in ten_mints()}


def photo_count(db):
    return db.connection.execute("SELECT COUNT(*) FROM universe_photos").fetchone()[0]


@pytest.mark.asyncio
async def test_a_photo_where_every_token_fails_is_stored_but_keeps_the_old_sweep(tmp_path, caplog):
    import logging

    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_mixed_photo(db, NOW - timedelta(hours=7), ten_mints(), [], ten_pins())
    drifted = [jup(f"x{i}", liquidity=10) for i in range(70)]                  # a renamed field: all 70 fail by one reason
    jupiter = FakeJupiter([drifted, drifted, [jup(m) for m in ten_mints()]])
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=jupiter, gecko=FakeGecko(),
                              dex_script=[[ref_item()]] * 5)
    feed.start()
    feed._logger = logging.getLogger("pe_test_collapse")          # the project logger may be non-propagating
    with caplog.at_level(logging.WARNING, logger="pe_test_collapse"):
        await feed.step()
    assert photo_count(db) == 2 and feed.stats["universe_collapse"] == 1       # the evidence is stored
    assert "event=feed_universe_collapse passed=0 previous=10" in caplog.text
    assert len(feed._mint_of) == 10 and not feed.pins_pending                  # the old universe stays, no pins queued
    assert set(ten_pins().values()) <= set(feed._dex.requests[0])             # the old pools are still swept
    clock.advance(3598)
    await feed.step()
    assert jupiter.calls == 1                                                  # the retry is in one hour, not six
    clock.advance(3)
    await feed.step()
    assert jupiter.calls == 2 and feed.stats["universe_collapse"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("passing, collapsed", [(4, True), (5, False), (6, False)])
async def test_a_photo_with_less_than_half_of_the_previous_passers_is_a_collapse(tmp_path, passing, collapsed):
    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_mixed_photo(db, NOW - timedelta(hours=7), ten_mints(), [], ten_pins())
    tokens = [jup(m) for m in ten_mints()[:passing]] + [jup(m, liquidity=10) for m in ten_mints()[passing:]]
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=FakeJupiter([tokens]),
                              gecko=FakeGecko(), dex_script=[[ref_item()]] * 3)
    feed.start()
    assert await feed.refresh_universe() is not None and photo_count(db) == 2
    assert (feed.stats["universe_collapse"] == 1) is collapsed
    assert feed.pins_pending is (not collapsed)


@pytest.mark.asyncio
async def test_start_walks_back_to_the_newest_photo_that_is_not_a_collapse_of_its_predecessor(tmp_path):
    names = [f"mint{i}" for i in range(70)]
    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_mixed_photo(db, NOW - timedelta(hours=3), names, [], {m: "p" + m[1:] for m in names})
    seed_mixed_photo(db, NOW - timedelta(minutes=30), names[:20], names[20:])           # 70 -> 20: a collapse
    jupiter = FakeJupiter([[jup(m) for m in names[:20]]])
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=jupiter, gecko=FakeGecko(),
                              dex_script=[[ref_item()]] * 3)
    feed.start()
    assert len(feed._mint_of) == 70                                           # the 70-passer photo, with its pins
    clock.advance(1799)
    await feed.step()
    assert jupiter.calls == 0                                                 # latest photo + 1 h is not yet due
    clock.advance(1801)
    await feed.step()
    assert jupiter.calls == 1
    seed_mixed_photo(db, NOW + timedelta(hours=1), names[:20], names[20:], {m: "p" + m[1:] for m in names[:20]})
    again, _, _, _ = make_feed(tmp_path / "b", universe=False, db=db, clock=clock, jupiter=FakeJupiter([]),
                               gecko=FakeGecko(), dex_script=[])
    again.start()
    assert len(again._mint_of) == 20                                          # [70, 20, ..., 20]: the last 20 is accepted


@pytest.mark.asyncio
async def test_a_lasting_drop_is_a_collapse_once_and_then_the_new_baseline(tmp_path):
    names = [f"mint{i}" for i in range(70)]
    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_mixed_photo(db, NOW - timedelta(hours=7), names, [], {m: "p" + m[1:] for m in names})
    drop = [jup(m) for m in names[:20]] + [jup(m, liquidity=10) for m in names[20:]]
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=FakeJupiter([drop, drop]),
                              gecko=FakeGecko(), dex_script=[[ref_item()]] * 5)
    feed.start()
    await feed.refresh_universe()
    assert feed.stats["universe_collapse"] == 1 and len(feed._mint_of) == 70 and not feed.pins_pending
    await feed.refresh_universe()
    assert feed.stats["universe_collapse"] == 1 and feed.pins_pending       # 20 -> 20 is accepted


@pytest.mark.asyncio
async def test_the_baseline_does_not_freeze_after_a_drop_below_ten_passers(tmp_path):
    names = [f"mint{i}" for i in range(20)]
    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_mixed_photo(db, NOW - timedelta(hours=7), names, [], {m: "p" + m[1:] for m in names})
    nine = [jup(m) for m in names[:9]] + [jup(m, liquidity=10) for m in names[9:]]
    feed, db, _, clock = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=FakeJupiter([nine] * 30),
                                   gecko=FakeGecko(), dex_script=[[ref_item()]] * 5)
    feed.start()
    await feed.refresh_universe()
    assert feed.stats["universe_collapse"] == 1 and len(feed._mint_of) == 20     # 20 -> 9 is a collapse
    await feed.refresh_universe()
    assert feed.stats["universe_collapse"] == 1 and feed.pins_pending            # 9 -> 9 is accepted
    while feed.pins_pending:
        await feed.step()
        clock.advance(1)
    assert set(feed._mint_of.values()) == set(names[:9])                         # the sweep is the 9 passers
    for _ in range(5):
        await feed.refresh_universe()
    assert feed.stats["universe_collapse"] == 1


@pytest.mark.asyncio
async def test_a_photo_with_no_passers_is_a_collapse_every_time(tmp_path):
    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_mixed_photo(db, NOW - timedelta(hours=7), ten_mints(), [], ten_pins())
    dead = [jup(f"x{i}", liquidity=10) for i in range(20)]
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=FakeJupiter([dead] * 3),
                              gecko=FakeGecko(), dex_script=[])
    feed.start()
    for _ in range(3):
        await feed.refresh_universe()
    assert feed.stats["universe_collapse"] == 3 and len(feed._mint_of) == 10 and photo_count(db) == 4


@pytest.mark.asyncio
async def test_start_with_only_collapsed_photos_has_an_empty_universe(tmp_path):
    db = Database.open(tmp_path / "m.db")
    seed_mixed_photo(db, NOW - timedelta(hours=1), [], ["a", "b"])
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, jupiter=FakeJupiter([]), dex_script=[])
    feed.start()
    assert feed._mint_of == {}


@pytest.mark.asyncio
async def test_the_reference_is_still_polled_every_sweep_interval_with_nothing_else_to_watch(tmp_path):
    feed, _, snaps, clock = make_feed(tmp_path, universe=False, dex_script=[[ref_item("100")], [ref_item("110")]])
    assert await feed.step() == 0.0 and feed._dex.requests == [[REF]]
    assert feed.sol_usd(make_snapshot(at=0)) == Decimal(100)
    clock.advance(200)
    assert await feed.step() == 2.0 and len(feed._dex.requests) == 1          # not yet a sweep interval later
    clock.advance(101)
    await feed.step()
    assert feed._dex.requests == [[REF], [REF]] and snaps == []
    assert feed.sol_usd(make_snapshot(at=301)) == Decimal(110)
    assert feed.scheduler.watches([("solana", REF)]) == []                    # no watch, no miss for anyone


# ---- raw-first completeness and ordering (final review, group 4) ----

@pytest.mark.asyncio
async def test_the_request_is_recorded_before_it_is_sent_and_survives_a_failure(tmp_path):
    seen = {}

    class Spy(FnDex):
        async def pairs(self, addresses):
            seen["rows_at_call"] = rows(db, "dexscreener_request")
            raise OSError("down")

    clock, db = Clock(), Database.open(tmp_path / "m.db")
    feed = Feed(MemecoinSettings(), dex=Spy(lambda a: []), gecko=FakeGecko(), jupiter=None, database=db, clock=clock)
    feed.use_universe({"mintA": "poolA"})
    await feed.step()
    assert seen["rows_at_call"] == [("batch", "dexscreener_request", {"addresses": ["poolA", REF]})]
    assert rows(db, "dexscreener_request") == seen["rows_at_call"]            # the failed request is still on record


@pytest.mark.asyncio
async def test_a_request_row_precedes_its_item_rows_and_never_counts_as_coverage(tmp_path):
    feed, db, _, _ = make_feed(tmp_path, dex_script=[[dex_item("poolA", base="mintA"), ref_item()]])
    await feed.step()
    order = [(r["pool_address"], r["source"]) for r in db.connection.execute(
        "SELECT * FROM meme_snapshots ORDER BY snapshot_id")]
    assert order == [("batch", "dexscreener_request"), ("poolA", "dexscreener"), (REF, "dexscreener")]
    start, end = NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    times = FeedRepository(db).snapshot_times("solana", ["batch", "poolA"], start, end)
    assert times[("solana", "batch")] == [] and len(times[("solana", "poolA")]) == 1


@pytest.mark.asyncio
async def test_the_new_sources_are_invisible_to_the_parsers_and_the_v1_replay(tmp_path):
    from prediction_engine.memecoin.normalize import parse_snapshot
    from prediction_engine.memecoin.replay import load_snapshots

    gecko = FakeGecko([SecondaryResult(SecondaryStatus.ALIVE, 5000.0, Decimal(1))])
    feed, db, _, clock = make_feed(tmp_path, dex_script=[[ref_item()]] * 3, universe=False, open_pools=lambda: {HELD},
                                   gecko=gecko)
    for _ in range(3):
        await feed.step()
        clock.advance(31)
    assert rows(db, "dexscreener_request") and rows(db, "verification")
    for source in ("dexscreener_request", "verification"):
        assert parse_snapshot(source, rows(db, source)[0][2], "solana", NOW) is None
    assert list(load_snapshots(db, NOW - timedelta(days=1), NOW + timedelta(days=1))) == []


@pytest.mark.asyncio
async def test_the_reference_is_processed_before_any_pool_of_the_same_response(tmp_path):
    seen = []
    feed, db, _, _ = make_feed(tmp_path, dex_script=[[dex_item("poolA", base="mintA"), ref_item("123")]])
    feed._on_snapshot = lambda snapshot: seen.append(feed.sol_usd(snapshot))
    await feed.step()
    assert seen == [Decimal(123)]                                              # the pool came first in the response
    assert [p for p, _, _ in rows(db)] == ["poolA", REF]                       # raw order is still the response order


@pytest.mark.asyncio
async def test_all_raw_rows_are_written_before_the_first_callback_runs(tmp_path):
    seen = []
    feed, db, _, _ = make_feed(tmp_path, dex_script=[[dex_item("poolA", base="mintA"), ref_item()]])
    feed._on_snapshot = lambda snapshot: seen.append(len(rows(db)))
    await feed.step()
    assert seen == [2]


@pytest.mark.asyncio
@pytest.mark.parametrize("price", ["0.0001", "1e9", "0", "100001", "0.99"])
async def test_an_implausible_sol_price_never_becomes_the_rate_and_is_counted(tmp_path, price):
    feed, _, snaps, _ = make_feed(tmp_path, dex_script=[[dex_item("poolA", base="mintA"), ref_item(price)]])
    await feed.step()
    assert feed.sol_usd(make_snapshot(at=0)) == Decimal(0)
    assert feed.stats["reference_implausible"] == (0 if price == "0" else 1)    # a zero price is simply unusable
    assert len(snaps) == 1                                                     # the pool itself is still recorded and emitted


# ---- penalty path uses a fresh clock (final review, group 5) ----

@pytest.mark.asyncio
async def test_a_slow_universe_refresh_does_not_leave_the_budget_stamped_with_the_stale_time(tmp_path):
    class SlowJupiter(FakeJupiter):
        async def verified_tokens(self):
            clock.advance(60)                                # the refresh took a minute
            return await super().verified_tokens()

    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_photo(db, NOW - timedelta(hours=7), ["mintA"], {"mintA": "poolA"})
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=SlowJupiter([[jup("mintA")]]),
                              gecko=FakeGecko(pools={"mintA": "poolA"}), dex_script=[[dex_item("poolA", base="mintA")]])
    feed.start()
    await feed.step()                                        # refresh (60 s) then the pin chunk
    assert feed.budget.wait_seconds(clock.now) == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_a_429_after_a_slow_refresh_cools_down_from_the_real_time_of_the_429(tmp_path):
    class SlowJupiter(FakeJupiter):
        async def verified_tokens(self):
            clock.advance(60)
            return await super().verified_tokens()

    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_photo(db, NOW - timedelta(hours=7), ["mintA"], {"mintA": "poolA"})
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=SlowJupiter([[jup("mintA")]]),
                              gecko=FakeGecko(pools={"mintA": "poolA"}), dex_script=[RateLimitedError(0)],
                              open_pools=lambda: {POOL_A})
    feed.start()
    await feed.step()                                        # a slow refresh, then the open position's call gets a 429
    assert feed.stats["rate_limited"] == 1 and feed.budget.wait_seconds(clock.now) == pytest.approx(60.0)


@pytest.mark.asyncio
async def test_a_pool_is_expected_only_from_the_slot_where_it_was_pinned(tmp_path):
    db, clock = Database.open(tmp_path / "m.db"), Clock()
    seed_photo(db, datetime(2026, 10, 9, 18, 0, tzinfo=UTC), ["mintA"], {"mintA": "poolA"})
    snapshots = SnapshotRepository(db)
    start = datetime(2026, 10, 9, 18, 0, tzinfo=UTC)
    for index in range(73):                                        # 18:00 until midnight, every five minutes
        snapshots.append("solana", "poolA", "dexscreener", start + timedelta(seconds=300 * index), {"i": index})
    clock.now = datetime(2026, 10, 10, 0, 0, 5, tzinfo=UTC)
    feed, _, _, _ = make_feed(tmp_path, universe=False, db=db, clock=clock, jupiter=FakeJupiter([]), dex_script=[])
    feed.start()
    assert coverage_rows(db) == {"2026-10-09": (73, 73, 1)}
