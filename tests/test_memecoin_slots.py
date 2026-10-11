import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, make_snapshot
from slot_helpers import BASE, at_slot, history

from prediction_engine.memecoin.slots import (
    RETAIN_SLOTS,
    SLOT_SECONDS,
    SlotGrid,
    build_grid,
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


S = BASE + 300


def cov(slots):
    return build_grid(history(slots)).coverage("MintA", S)


def test_a_full_day_and_its_anchor_are_warm():
    c = cov(range(300))
    assert (c.observed, c.max_gap, c.anchored, c.warm) == (288, 0, True, True)


def test_a_coin_seen_for_less_than_the_anchor_is_cold():
    c = cov(range(13, 300))                           # nothing observed in [s-300, s-288]
    assert (c.observed, c.max_gap, c.anchored, c.warm) == (287, 1, False, False)


def test_a_gap_of_twelve_slots_is_allowed_and_thirteen_is_not():
    twelve = cov([k for k in range(300) if not 100 <= k < 112])
    thirteen = cov([k for k in range(300) if not 100 <= k < 113])
    assert twelve.max_gap == 12 and twelve.warm
    assert thirteen.max_gap == 13 and not thirteen.warm


def test_needs_260_of_288_observed_slots():
    missing = {k for k in range(12, 300) if k % 10 == 0}            # 28 single-slot holes
    enough = cov([k for k in range(300) if k not in missing])
    short = cov([k for k in range(300) if k not in missing | {15}])
    assert enough.observed == 260 and enough.warm
    assert short.observed == 259 and not short.warm


def test_the_high_reads_the_previous_288_slots_only():
    snaps = history(range(300))
    snaps[5] = at_slot(5, price="9.00")              # slot 5 is outside [s-288, s-1]
    snaps[200] = at_slot(200, price="1.50")
    assert build_grid(snaps).max_price("MintA", S) == Decimal("1.50")
    assert SlotGrid().max_price("MintA", S) is None


def test_answers_depend_only_on_the_retained_horizon():
    rng = random.Random(7)
    snaps = []
    for k in range(900):
        for mint in ("MintA", "MintB"):
            if rng.random() < 0.08:
                continue
            snaps.append(at_slot(k, offset=rng.choice([0, 30, 90]), mint=mint, price=f"{1 + rng.random():.4f}"))
            if rng.random() < 0.3:
                snaps.append(at_slot(k, offset=200, mint=mint, price="5.0000"))     # tier-0 repeat, same slot
    full = build_grid(snaps)
    last = snaps[-1].received_timestamp
    tail = build_grid([s for s in snaps if s.received_timestamp >= preload_start(last)])
    end = slot_of(last)
    for mint in ("MintA", "MintB"):
        for slot in (end, end - 1):
            assert full.coverage(mint, slot) == tail.coverage(mint, slot)
            assert full.max_price(mint, slot) == tail.max_price(mint, slot)
            assert full.get(mint, slot) == tail.get(mint, slot)
            assert full.get(mint, slot - 12) == tail.get(mint, slot - 12)
            assert full.previous(mint, slot) == tail.previous(mint, slot)


def test_mints_that_went_silent_are_forgotten_and_return_cold():
    grid = SlotGrid()
    for k in range(300):
        grid.observe(at_slot(k, mint="Gone"))
    assert grid.coverage("Gone", BASE + 300).warm
    for k in range(300, 300 + RETAIN_SLOTS + 2):
        grid.observe(at_slot(k, mint="Live"))
    assert "Gone" not in grid._series and "Gone" not in grid._last
    assert set(grid._series) == {"Live"} and len(grid._series["Live"]) <= RETAIN_SLOTS
    back = 300 + RETAIN_SLOTS + 3
    assert grid.observe(at_slot(back, mint="Gone")) is not None
    coverage = grid.coverage("Gone", BASE + back)
    assert not coverage.warm and coverage.observed == 0 and not coverage.anchored


def test_memory_stays_bounded_with_churning_mints():
    grid = SlotGrid()
    for k in range(3 * RETAIN_SLOTS):
        grid.observe(at_slot(k, mint=f"M{k}"))
    assert len(grid._series) <= RETAIN_SLOTS + 1 and len(grid._last) <= RETAIN_SLOTS + 1
