from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, make_snapshot
from slot_helpers import BASE, at_slot

from prediction_engine.memecoin.slots import (
    RETAIN_SLOTS,
    SLOT_SECONDS,
    SlotGrid,
    preload_start,
    slot_of,
    slot_start,
)


def test_slot_of_is_exact_and_needs_a_timezone():
    assert slot_of(datetime(1970, 1, 1, 0, 5, tzinfo=UTC)) == 1
    assert slot_of(datetime(1970, 1, 1, 0, 4, 59, 999999, tzinfo=UTC)) == 0
    assert slot_start(slot_of(NOW)) == NOW
    with pytest.raises(ValueError, match="timezone"):
        slot_of(datetime(2026, 10, 9, 12, 0))  # noqa: DTZ001 - naive on purpose


def test_preload_start_is_slot_aligned_and_covers_the_horizon():
    start = preload_start(NOW + timedelta(seconds=123))
    assert start == NOW - timedelta(seconds=RETAIN_SLOTS * SLOT_SECONDS)
    assert slot_start(slot_of(start)) == start


def test_only_the_first_snapshot_of_a_slot_counts():
    grid = SlotGrid()
    first = grid.observe(at_slot(0, price="1.00"))
    assert first is not None and first.slot == BASE and first.mint == "MintA"
    assert grid.observe(at_slot(0, offset=30, price="2.00")) is None
    assert grid.get("MintA", BASE).price_usd == Decimal("1.00")
    assert grid.observe(at_slot(1, price="3.00")).price_usd == Decimal("3.00")


def test_late_rows_and_rows_without_a_mint_are_ignored():
    grid = SlotGrid()
    grid.observe(at_slot(5))
    assert grid.observe(at_slot(3)) is None
    assert grid.observe(make_snapshot(at=6 * 300)) is None          # token_address is None
    assert grid.get("MintA", BASE + 3) is None


def test_the_series_is_keyed_by_mint_and_keeps_the_pool_of_each_slot():
    grid = SlotGrid()
    grid.observe(at_slot(0, pool="pool-1"))
    grid.observe(at_slot(1, pool="pool-2"))
    assert grid.get("MintA", BASE + 1).pool_address == "pool-2"
    assert grid.previous("MintA", BASE + 1).pool_address == "pool-1"
    assert grid.previous("MintA", BASE) is None


def test_windows_are_read_with_get():
    obs = SlotGrid().observe(at_slot(0))              # the helper has m5, m15, h1 but no h24
    assert obs.h1_change_pct == Decimal(10) and obs.h24_change_pct is None


def test_history_older_than_the_horizon_is_dropped():
    grid = SlotGrid()
    grid.observe(at_slot(0))
    grid.observe(at_slot(1))
    grid.observe(at_slot(RETAIN_SLOTS))
    assert grid.get("MintA", BASE) is None
    assert grid.get("MintA", BASE + 1) is not None
