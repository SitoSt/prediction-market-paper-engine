"""Feed changes for plan C: recorded state changes, fatal callbacks, a failing open pool that yields its turn."""

import sqlite3
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, dex_item, make_snapshot
from test_feed import DEAD, HELD, REF, Clock, FakeGecko, make_feed, ref_item, rows

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.feed import CallbackFatal, Feed
from prediction_engine.memecoin.verification import VerifyState
from prediction_engine.memecoin.watch import WSOL, SolUsdTracker
from prediction_engine.storage import Database


@pytest.mark.asyncio
async def test_every_state_change_is_recorded_as_a_watch_state_row_before_the_callback(tmp_path):
    gecko = FakeGecko([DEAD, DEAD])
    feed, db, _, clock = make_feed(tmp_path, dex_script=[[ref_item()]] * 4, universe=False,
                                   open_pools=lambda: {HELD}, gecko=gecko)
    for _ in range(3):
        await feed.step()
        clock.advance(31)
    clock.advance(1800)
    await feed.step()
    recorded = [(pool, raw["state"]) for pool, _, raw in rows(db, "watch_state")]
    assert recorded == [("held", "missing"), ("held", "verifying"), ("held", "dead_confirmed")]
    assert [state.value for _, state in feed.verifications] == [state for _, state in recorded]


@pytest.mark.asyncio
async def test_a_sqlite_error_or_a_fatal_callback_stops_the_feed(tmp_path):
    for index, fault in enumerate((sqlite3.OperationalError("disk"), CallbackFatal("operator"))):
        database = Database.open(tmp_path / f"m{index}.db")

        def boom(_snapshot, fault=fault):
            raise fault

        feed = Feed(MemecoinSettings(), dex=_Dex([[dex_item("poolA", base="mintA"), ref_item()]]), gecko=FakeGecko(),
                    jupiter=None, database=database, on_snapshot=boom, clock=Clock())
        feed.use_universe({"mintA": "poolA"})
        with pytest.raises(type(fault)):
            await feed.step()
        assert feed.stats["callback_errors"] == 0


@pytest.mark.asyncio
async def test_an_ordinary_callback_error_is_still_counted_and_skipped(tmp_path):
    def boom(_snapshot):
        raise ValueError("bug")

    feed = Feed(MemecoinSettings(), dex=_Dex([[dex_item("poolA", base="mintA"), ref_item()]]), gecko=FakeGecko(),
                jupiter=None, database=Database.open(tmp_path / "m.db"), on_snapshot=boom, clock=Clock())
    feed.use_universe({"mintA": "poolA"})
    assert await feed.step() == 0.0 and feed.stats["callback_errors"] == 1


class _Dex:
    """Scripted first, then answers by address: the open pool 'held' always fails, everything else is fine."""

    def __init__(self, script=()):
        self.script = list(script)
        self.requests = []

    async def pairs(self, addresses):
        self.requests.append(list(addresses))
        if self.script:
            return self.script.pop(0)
        if "held" in addresses:
            raise OSError("this pool always breaks the request")
        return [dex_item(a, base="mintA") if a != REF else ref_item() for a in addresses]


@pytest.mark.asyncio
async def test_an_open_pool_that_always_fails_yields_its_turn_and_is_eventually_verified(tmp_path):
    clock = Clock()
    feed = Feed(MemecoinSettings(), dex=_Dex(), gecko=FakeGecko([DEAD] * 10), jupiter=None,
                database=Database.open(tmp_path / "m.db"), open_positions=lambda: {HELD}, clock=clock)
    feed.use_universe({"mintA": "poolA"})
    references = []
    while clock.now < NOW + timedelta(hours=2):
        wait = await feed.step()
        if feed._last_reference_at is not None and (not references or references[-1] != feed._last_reference_at):
            references.append(feed._last_reference_at)
        clock.advance(max(wait, 1.0))
    assert len(references) >= 20                                   # the sweep and the SOL rate kept running
    assert any("poolA" in request and "held" not in request for request in feed._dex.requests)
    assert feed.scheduler.watch(HELD).state in (VerifyState.VERIFYING, VerifyState.DEAD_CONFIRMED)


@pytest.mark.asyncio
async def test_a_whole_feed_outage_never_counts_a_miss_for_a_lone_open_pool(tmp_path):
    feed, _, _, clock = make_feed(tmp_path, dex_script=[OSError("down")] * 40, universe=False,
                                  open_pools=lambda: {HELD})
    for _ in range(40):
        await feed.step()
        clock.advance(61)
    assert feed.scheduler.watch(HELD).consecutive_misses == 0


def test_the_tracker_answers_for_an_instant():
    tracker = SolUsdTracker(timedelta(seconds=900))
    tracker.update(make_snapshot(pool=REF, price="150", token=WSOL))
    assert tracker.at(NOW + timedelta(seconds=10)) == Decimal(150)
    assert tracker.at(NOW + timedelta(seconds=901)) == 0 and tracker.at(NOW - timedelta(seconds=1)) == 0


@pytest.mark.asyncio
async def test_a_batch_end_follows_the_emitted_pools_and_precedes_their_state_changes(tmp_path):
    calls = []
    feed = Feed(MemecoinSettings(), dex=_Dex([[dex_item("poolA", base="mintA"), ref_item()], [ref_item()]]),
                gecko=FakeGecko(), jupiter=None, database=Database.open(tmp_path / "m.db"), clock=Clock(),
                on_snapshot=lambda s: calls.append(("snap", s.pool_address)),
                on_verification=lambda key, state, at: calls.append(("state", key[1])),
                on_batch_end=lambda at: calls.append(("batch", at)))
    feed.use_universe({"mintA": "poolA"})
    await feed.step()
    assert calls[:2] == [("snap", "poolA"), ("batch", NOW)]
    calls.clear()
    feed._clock.advance(400)
    await feed.step()                                            # nothing emitted: no batch end
    assert ("batch", NOW + timedelta(seconds=400)) not in calls


def _fail_watch_state_rows(feed, monkeypatch, state=None):
    original = feed._snapshots.append

    def append(network, pool, source, received, raw):
        if source == "watch_state" and (state is None or raw["state"] == state):
            raise sqlite3.OperationalError("disk full")
        return original(network, pool, source, received, raw)

    monkeypatch.setattr(feed._snapshots, "append", append)


def _stored_state(database, key):
    from prediction_engine.memecoin.feed_storage import FeedRepository

    watch = FeedRepository(database).load_watches().get(key)
    return None if watch is None else watch.state


@pytest.mark.asyncio
async def test_a_second_source_state_change_is_never_saved_without_its_watch_state_row(tmp_path, monkeypatch):
    feed, db, _, clock = make_feed(tmp_path, dex_script=[[ref_item()]] * 4, universe=False,
                                   open_pools=lambda: {HELD}, gecko=FakeGecko([DEAD, DEAD]))
    for _ in range(3):
        await feed.step()
        clock.advance(31)
    clock.advance(1800)
    _fail_watch_state_rows(feed, monkeypatch, "dead_confirmed")
    with pytest.raises(sqlite3.OperationalError):
        await feed.step()
    assert _stored_state(db, HELD) is not VerifyState.DEAD_CONFIRMED


@pytest.mark.asyncio
async def test_a_lone_failure_miss_is_never_saved_without_its_watch_state_row(tmp_path, monkeypatch):
    from prediction_engine.memecoin.watch import Batch

    feed, db, _, _ = make_feed(tmp_path, dex_script=[], universe=False, open_pools=lambda: {HELD})
    feed.scheduler.mark_failure([HELD], NOW)
    feed._last_reference_at = NOW + timedelta(seconds=30)      # the reference answered after that failure
    before = feed.scheduler.watch(HELD).state
    _fail_watch_state_rows(feed, monkeypatch)
    with pytest.raises(sqlite3.OperationalError):
        feed._lone_failure_miss(Batch((HELD,), True), NOW + timedelta(seconds=60))
    assert _stored_state(db, HELD) in (None, before)
