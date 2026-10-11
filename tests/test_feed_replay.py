"""The replay reader must hand over exactly what the live feed emitted, in the same order and with the same rate."""

from datetime import timedelta

import pytest
from memecoin_helpers import NOW, dex_item
from test_feed import DEAD, HELD, Clock, FakeDex, FakeGecko, ref_item
from test_feed_storage import ev

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.feed import Feed
from prediction_engine.memecoin.feed_replay import (
    BatchEndEvent,
    FeedEventReader,
    SnapshotEvent,
    StateEvent,
    UniverseHistory,
)
from prediction_engine.memecoin.feed_storage import FeedRepository
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database


@pytest.mark.asyncio
async def test_the_reader_reproduces_the_live_callbacks_and_rates(tmp_path):
    database = Database.open(tmp_path / "m.db")
    repo = FeedRepository(database)
    for mint, pool in (("mintA", "poolA"), ("mintB", "poolB")):
        repo.pin(mint, "solana", pool, 1, NOW)
    clock = Clock()
    live = []
    script = [
        [dex_item("poolA", base="mintA", price="1.0"), dex_item("poolA", base="mintA", price="9.0"),   # duplicate
         dex_item("poolB", base="wrong"), dex_item("poolC", base="mintC", price=None), ref_item("150")],  # ref last
        [dex_item("poolA", base="mintA", price="1.1"), ref_item("151")],
        [ref_item("152")], [ref_item("153")],                                 # the others go missing
        [dex_item("poolA", base="mintA", price="1.2"), dex_item("held", base="mintH"), ref_item("155")],
    ]
    feed = Feed(MemecoinSettings(), dex=FakeDex(script), gecko=FakeGecko([DEAD] * 20), jupiter=None, database=database,
                open_positions=lambda: {HELD},
                on_snapshot=lambda s: live.append(("snap", s, feed.sol_usd(s))),
                on_verification=lambda key, state, at: live.append(("state", key, state, at)),
                on_batch_end=lambda at: live.append(("batch", at)), clock=clock)
    feed.use_universe({"mintA": "poolA", "mintB": "poolB", "mintC": "poolC"})
    for _ in range(5):
        await feed.step()
        clock.advance(301)
    reader = FeedEventReader(database, MemecoinSettings())
    replayed = []
    for event in reader.events():
        if isinstance(event, SnapshotEvent):
            replayed.append(("snap", event.snapshot, reader.sol_usd(event.snapshot)))
        elif isinstance(event, BatchEndEvent):
            replayed.append(("batch", event.at))
        else:
            assert isinstance(event, StateEvent)
            replayed.append(("state", event.key, event.state, event.at))
    kinds = [entry[0] for entry in live]
    assert kinds.count("snap") == 4 and kinds.count("state") >= 6 and kinds.count("batch") == 3
    assert kinds[:2] == ["snap", "batch"]                     # the batch ends after its pools, before its states
    assert replayed == live


@pytest.mark.asyncio
async def test_bounds_select_by_id_and_by_receipt_time(tmp_path):
    database = Database.open(tmp_path / "m.db")
    clock = Clock()
    feed = Feed(MemecoinSettings(), dex=FakeDex([[dex_item("poolA", base="mintA"), ref_item()]] * 3), gecko=FakeGecko(),
                jupiter=None, database=database, clock=clock)
    feed.use_universe({"mintA": "poolA"})
    for _ in range(3):
        await feed.step()
        clock.advance(301)
    def pools(**bounds):
        events = FeedEventReader(database, MemecoinSettings()).events(**bounds)
        return [e.snapshot_id for e in events if isinstance(e, SnapshotEvent)]

    reader = FeedEventReader(database, MemecoinSettings())
    ids = pools()
    assert len(ids) == 3
    assert pools(after_id=ids[0]) == ids[1:] and pools(before_id=ids[2]) == ids[:2]
    assert pools(start=NOW + timedelta(seconds=300)) == ids[1:]
    assert reader.last_snapshot_id() >= ids[-1]


def test_the_universe_is_the_latest_accepted_photo_at_that_instant(tmp_path):
    database = Database.open(tmp_path / "m.db")
    repo = FeedRepository(database)
    universe = UniverseHistory(database)
    assert universe(NOW) == frozenset()
    many = [ev(f"m{i:02d}", True) for i in range(12)]
    repo.save_photo(NOW, many, {}, {})
    repo.save_photo(NOW + timedelta(hours=6), many[:3], {}, {})              # a collapse: 3 of 12
    repo.save_photo(NOW + timedelta(hours=12), many[:3] + [ev("new", True)], {}, {})   # same level again: accepted
    assert universe(NOW - timedelta(seconds=1)) == frozenset()
    assert universe(NOW + timedelta(hours=7)) == frozenset(f"m{i:02d}" for i in range(12))
    assert universe(NOW + timedelta(hours=13)) == frozenset({"m00", "m01", "m02", "new"})
    assert universe(NOW + timedelta(hours=1)) == frozenset(f"m{i:02d}" for i in range(12))   # memoized, still right


def test_rows_are_replayed_in_arrival_order_even_if_the_clock_stepped_back(tmp_path):
    database = Database.open(tmp_path / "m.db")
    rows = SnapshotRepository(database)
    for seconds, price in ((10, "1.0"), (5, "2.0")):                       # the second batch arrived later
        when = NOW + timedelta(seconds=seconds)
        rows.append("solana", "batch", "dexscreener_request", when, {"addresses": ["poolA"]})
        rows.append("solana", "poolA", "dexscreener", when, dex_item("poolA", base="mintA", price=price))
    prices = [str(e.snapshot.price_usd) for e in FeedEventReader(database, MemecoinSettings()).events()
              if isinstance(e, SnapshotEvent)]
    assert prices == ["1.0", "2.0"]


def test_dexscreener_rows_before_any_request_row_were_never_emitted(tmp_path):
    database = Database.open(tmp_path / "m.db")
    SnapshotRepository(database).append("solana", "poolA", "dexscreener", NOW, dex_item("poolA", base="mintA"))
    assert list(FeedEventReader(database, MemecoinSettings()).events()) == []
