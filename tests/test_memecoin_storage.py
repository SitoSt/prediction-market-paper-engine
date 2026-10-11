from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, raw_item
from test_memecoin_models import trade

from prediction_engine.memecoin.storage import SnapshotRepository, TradeRepository
from prediction_engine.storage import Database
from prediction_engine.storage.database import SCHEMA_VERSION


@pytest.fixture
def database(tmp_path):
    db = Database.open(tmp_path / "m.db")
    yield db
    db.close()


def test_schema_is_v8_with_meme_tables(tmp_path):
    db = Database.open(tmp_path / "m.db")
    assert SCHEMA_VERSION == 8 and db.schema_version == 8
    assert {"meme_snapshots", "meme_trades", "meme_judgments"} <= db.table_names()
    db.close()


def test_v7_and_v8_migrations_are_idempotent_when_rerun(tmp_path):
    db = Database.open(tmp_path / "m.db")
    db.connection.execute("DELETE FROM schema_migrations WHERE version >= 7")
    db.close()
    reopened = Database.open(tmp_path / "m.db")
    assert reopened.schema_version == 8
    reopened.close()


def test_snapshots_come_back_in_receipt_then_insertion_order(database):
    repo = SnapshotRepository(database)
    later = repo.append("solana", "a", "gt", NOW + timedelta(seconds=10), raw_item("a"))
    first = repo.append("solana", "b", "gt", NOW, raw_item("b"))
    tie_one = repo.append("solana", "c", "gt", NOW + timedelta(seconds=5), raw_item("c"))
    tie_two = repo.append("solana", "d", "gt", NOW + timedelta(seconds=5), raw_item("d"))

    stored = list(repo.iter_range(NOW, NOW + timedelta(seconds=60)))

    assert [item.snapshot_id for item in stored] == [first, tie_one, tie_two, later]
    assert stored[0].raw["attributes"]["address"] == "b"
    assert stored[0].received == NOW


def test_iter_range_is_inclusive_and_empty_ranges_are_fine(database):
    repo = SnapshotRepository(database)
    repo.append("solana", "a", "gt", NOW, raw_item("a"))
    assert len(list(repo.iter_range(NOW, NOW))) == 1
    assert list(repo.iter_range(NOW + timedelta(seconds=1), NOW + timedelta(seconds=9))) == []


def test_for_pool_returns_only_that_pool_in_order(database):
    repo = SnapshotRepository(database)
    repo.append("solana", "a", "gt", NOW + timedelta(seconds=2), raw_item("a"))
    repo.append("solana", "b", "gt", NOW + timedelta(seconds=1), raw_item("b"))
    repo.append("solana", "a", "gt", NOW, raw_item("a"))
    assert [item.received for item in repo.for_pool("solana", "a")] == [NOW, NOW + timedelta(seconds=2)]


def test_trades_round_trip_with_exact_decimals_and_insertion_order(database):
    repo = TradeRepository(database)
    buy = trade(trade_id="t1", usd_amount=Decimal("10.123456789"), impact=Decimal("0.00995"))
    rejected = trade(trade_id="t2", status="rejected", reason="slippage", quantity=Decimal(0), price_usd=None)
    repo.record("run-1", buy)
    repo.record("run-1", rejected)
    repo.record("other", trade(trade_id="t1"))

    assert repo.list("run-1") == [buy, rejected]
    assert repo.list("missing") == []


def test_duplicate_trade_id_in_a_run_is_rejected(database):
    repo = TradeRepository(database)
    repo.record("run-1", trade(trade_id="t1"))
    with pytest.raises(Exception, match="UNIQUE|constraint"):
        repo.record("run-1", trade(trade_id="t1"))
