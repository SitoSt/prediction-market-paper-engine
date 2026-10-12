"""`write_series` is the shared fixture of every plan D test: pin down what it writes."""

from datetime import timedelta

from edge_helpers import REF, write_series
from memecoin_helpers import NOW

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.feed_replay import (
    FeedEventReader,
    SnapshotEvent,
    UniverseHistory,
)
from prediction_engine.memecoin.slots import slot_of
from prediction_engine.storage import Database


def snapshots(db):
    reader = FeedEventReader(db, MemecoinSettings())
    return reader, [e.snapshot for e in reader.events() if isinstance(e, SnapshotEvent)]


def test_one_request_one_reference_and_one_row_per_pool_and_slot(tmp_path):
    db = Database.open(tmp_path / "m.db")
    written = write_series(db, {"poolA": "mintA", "poolB": "mintB"}, range(3))
    assert written.pool_rows == 6 and sorted(written.request_ids) == [0, 1, 2]
    reader, found = snapshots(db)
    assert [(s.pool_address, s.token_address, slot_of(s.received_timestamp) - slot_of(NOW)) for s in found] == [
        (pool, mint, k) for k in range(3) for pool, mint in (("poolA", "mintA"), ("poolB", "mintB"))]
    assert reader.sol_usd(found[-1]) == 150 and REF not in {s.pool_address for s in found}
    assert found[0].received_timestamp == NOW + timedelta(seconds=1.5)
    db.close()


def test_a_none_price_is_a_gap_and_a_none_rate_writes_no_reference(tmp_path):
    db = Database.open(tmp_path / "m.db")
    write_series(db, {"poolA": "mintA"}, range(4), price=lambda pool, k: None if k == 1 else "2.5",
                 rate=lambda k: None if k >= 2 else "140")
    reader, found = snapshots(db)
    assert [slot_of(s.received_timestamp) - slot_of(NOW) for s in found] == [0, 2, 3]
    assert reader.sol_usd(found[0]) == 140
    db.close()


def test_the_universe_photo_follows_the_callable_and_slots_keep_the_given_order(tmp_path):
    db = Database.open(tmp_path / "m.db")
    written = write_series(db, {"poolA": "mintA", "poolB": "mintB"}, [2, 0, 1],
                 universe=lambda k: ["mintA"] if k < 2 else ["mintA", "mintB"])
    history = UniverseHistory(db)
    assert history(NOW + timedelta(seconds=1)) == {"mintA"}
    assert history(NOW + timedelta(seconds=2 * 300 + 1)) == {"mintA", "mintB"}
    assert written.request_ids[2] < written.request_ids[0] < written.request_ids[1]       # slot 2 went in first
    db.close()
