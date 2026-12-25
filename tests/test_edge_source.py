"""The evaluator reads a COPY of a finished backup, refuses a live base and proves the original did not change."""

import sqlite3
from datetime import timedelta

import pytest
from memecoin_helpers import NOW, dex_item

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.edge.source import (
    SourceChanged,
    SourceIsLive,
    file_sha256,
    first_request_id,
    open_source,
)
from prediction_engine.memecoin.feed import REQUEST_SOURCE
from prediction_engine.memecoin.feed_replay import FeedEventReader, SnapshotEvent
from prediction_engine.memecoin.feed_storage import FeedRepository
from prediction_engine.memecoin.normalize import DEX_SOURCE
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database


def at(seconds):
    return NOW + timedelta(seconds=seconds)


def recorded(path, batches=3):
    """`batches` batches of one pool: the request at 300*k + 1 s, the pool row 1 s after it."""
    database = Database.open(path)
    FeedRepository(database).pin("mintA", "solana", "poolA", 1, NOW)
    rows = SnapshotRepository(database)
    for k in range(batches):
        rows.append("solana", "batch", REQUEST_SOURCE, at(300 * k + 1), {"addresses": ["poolA"]})
        rows.append("solana", "poolA", DEX_SOURCE, at(300 * k + 2), dex_item("poolA", base="mintA", price=f"1.{k}"))
    return database


def backup(tmp_path, name="source.backup"):
    live = recorded(tmp_path / "live.db")
    destination = tmp_path / name
    live.backup(destination)
    live.close()
    return destination


def test_the_first_request_id_skips_the_rows_of_a_half_started_batch(tmp_path):
    database = recorded(tmp_path / "m.db")
    ids = [row[0] for row in database.connection.execute(
        "SELECT snapshot_id FROM meme_snapshots WHERE source = ? ORDER BY snapshot_id", (REQUEST_SOURCE,))]
    assert first_request_id(database, at(0)) == ids[0]
    assert first_request_id(database, at(1)) == ids[0]                  # equal instant counts
    assert first_request_id(database, at(1.5)) == ids[1]                # mid-batch: the NEXT request
    assert first_request_id(database, at(2 * 300 + 1.5)) is None        # no request at or after
    database.close()


def test_starting_mid_batch_equals_starting_at_the_next_request(tmp_path):
    """No `watch_state` rows in this fixture: a state change inside the skipped part would still be emitted."""
    database = recorded(tmp_path / "m.db")
    settings = MemecoinSettings()

    def snapshot_ids(**bounds):
        return [e.snapshot_id for e in FeedEventReader(database, settings).events(**bounds)
                if isinstance(e, SnapshotEvent)]

    mid = snapshot_ids(start=at(1.5))                                   # the pool row of batch 0 is in the range
    request = first_request_id(database, at(1.5))
    assert mid == snapshot_ids(start=at(300 + 1)) == snapshot_ids(after_id=request - 1)
    assert len(mid) == 2                                                # batches 1 and 2 only
    database.close()


def test_the_copy_is_read_from_scratch_and_the_original_is_untouched(tmp_path):
    original = backup(tmp_path)
    before = sorted(p.name for p in tmp_path.iterdir())
    source = open_source(original, tmp_path / "scratch")
    assert source.copy_path.parent == tmp_path / "scratch" and source.copy_path != original
    assert source.original_sha256 == file_sha256(original)
    assert source.database.connection.execute("SELECT COUNT(*) FROM meme_snapshots").fetchone()[0] == 6
    with pytest.raises(sqlite3.OperationalError):
        source.database.connection.execute("DELETE FROM meme_snapshots")           # read-only
    source.verify_unchanged()
    source.close()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name != "scratch") == before     # nothing next to it


def test_a_changed_original_is_reported(tmp_path):
    original = backup(tmp_path)
    source = open_source(original, tmp_path / "scratch")
    with original.open("ab") as handle:
        handle.write(b"x")
    with pytest.raises(SourceChanged):
        source.verify_unchanged()
    source.close()


def test_a_non_empty_wal_next_to_the_original_means_a_live_base(tmp_path):
    original = backup(tmp_path)
    (tmp_path / "source.backup-wal").write_bytes(b"frame")
    with pytest.raises(SourceIsLive):
        open_source(original, tmp_path / "scratch")


def test_an_empty_wal_is_tolerated(tmp_path):
    original = backup(tmp_path)
    (tmp_path / "source.backup-wal").write_bytes(b"")
    source = open_source(original, tmp_path / "scratch")
    source.close()


def test_running_twice_into_the_same_scratch_works(tmp_path):
    original = backup(tmp_path)
    for _ in range(2):
        source = open_source(original, tmp_path / "scratch")
        source.verify_unchanged()
        source.close()


def test_a_missing_backup_and_a_non_paper_file_are_refused(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_source(tmp_path / "nope.backup", tmp_path / "scratch")
    junk = tmp_path / "junk.db"
    sqlite3.connect(junk).close()
    with pytest.raises(RuntimeError):
        open_source(junk, tmp_path / "scratch")
