"""The scratch series keeps the first (pool, slot) row and hashes to the same value however it was written."""

from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW

from prediction_engine.memecoin.edge.series import ObsRow, SeriesStore
from prediction_engine.memecoin.slots import slot_of

BASE = slot_of(NOW)


def row(pool="poolA", k=0, *, price="1.00", liquidity="100000", sol_usd="150", mint="mintA", snapshot_id=None,
        offset=1.0):
    return ObsRow(pool_address=pool, mint=mint, slot=BASE + k, snapshot_id=snapshot_id if snapshot_id is not None else k + 1,
                  received_at=NOW + timedelta(seconds=k * 300 + offset), price_usd=Decimal(price),
                  liquidity_usd=Decimal(liquidity), sol_usd=Decimal(sol_usd))


def test_the_first_row_of_a_pool_and_slot_wins(tmp_path):
    store = SeriesStore(tmp_path / "s.db")
    assert store.add(row(price="1.00")) is True
    assert store.add(row(price="9.99", offset=2.0)) is False
    assert store.get("poolA", BASE).price_usd == Decimal("1.00")
    assert store.get("poolA", BASE + 1) is None and store.get("poolB", BASE) is None
    store.close()


def test_decimals_and_instants_round_trip_exactly(tmp_path):
    store = SeriesStore(tmp_path / "s.db")
    original = row(price="0.000012345678901234567890123", liquidity="123456.789", sol_usd="149.5", offset=0.123456)
    store.add(original)
    assert store.get("poolA", BASE) == original
    store.close()


def test_rows_after_is_ascending_and_bounded(tmp_path):
    store = SeriesStore(tmp_path / "s.db")
    for k in (5, 1, 3, 2, 4):
        store.add(row(k=k, snapshot_id=k))
    store.add(row("poolB", k=2, mint="mintB"))
    assert [r.slot - BASE for r in store.rows_after("poolA", BASE + 1)] == [2, 3, 4, 5]
    assert [r.slot - BASE for r in store.rows_after("poolA", BASE + 1, until_slot=BASE + 3)] == [2, 3]
    assert list(store.rows_after("poolZ", BASE)) == []
    assert store.pools() == frozenset({"poolA", "poolB"})
    store.close()


def test_first_at_or_after_is_by_instant_in_slot_order(tmp_path):
    store = SeriesStore(tmp_path / "s.db")
    for k in (0, 1, 2):
        store.add(row(k=k))
    assert store.first_at_or_after("poolA", NOW + timedelta(seconds=1.0)).slot == BASE          # equal counts
    assert store.first_at_or_after("poolA", NOW + timedelta(seconds=1.000001)).slot == BASE + 1
    assert store.first_at_or_after("poolA", NOW + timedelta(seconds=601.000001)) is None
    assert store.first_at_or_after("poolZ", NOW) is None
    store.close()


def test_a_naive_instant_is_refused(tmp_path):
    from dataclasses import replace
    store = SeriesStore(tmp_path / "s.db")
    with pytest.raises(ValueError):
        store.add(replace(row(), received_at=NOW.replace(tzinfo=None)))
    store.close()


@pytest.mark.parametrize("batch", [1, 7, 1000])
def test_the_hash_does_not_depend_on_how_the_writes_were_chunked(tmp_path, batch):
    rows = [row(pool, k, price=f"{1 + k / 100}", mint=mint) for pool, mint in (("poolA", "mintA"), ("poolB", "mintB"))
            for k in range(20)]
    reference = SeriesStore(tmp_path / "ref.db", batch=1)
    for item in rows:
        reference.add(item)
    chunked = SeriesStore(tmp_path / f"c{batch}.db", batch=batch)
    for item in reversed(rows):                                     # other insertion order, distinct keys
        chunked.add(item)
    assert chunked.content_sha256() == reference.content_sha256()
    reference.close()
    chunked.close()


def test_the_hash_changes_with_any_stored_field_and_an_empty_store_has_one(tmp_path):
    from dataclasses import replace
    empty = SeriesStore(tmp_path / "e.db")
    first = SeriesStore(tmp_path / "a.db")
    first.add(row())
    other = SeriesStore(tmp_path / "b.db")
    other.add(replace(row(), sol_usd=Decimal(151)))
    assert len({empty.content_sha256(), first.content_sha256(), other.content_sha256()}) == 3
    for store in (empty, first, other):
        store.close()


def test_a_reopened_store_keeps_its_rows(tmp_path):
    store = SeriesStore(tmp_path / "s.db", batch=100)
    store.add(row())
    digest = store.content_sha256()
    store.close()
    again = SeriesStore(tmp_path / "s.db")
    assert again.get("poolA", BASE) is not None and again.content_sha256() == digest
    again.close()
