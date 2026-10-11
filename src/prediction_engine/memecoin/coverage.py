"""Daily coverage metric: share of (pool, slot) pairs with an observation fresh enough at the end of the slot."""

from __future__ import annotations

from bisect import bisect_right
from datetime import UTC, date, datetime, timedelta

PoolKey = tuple[str, str]


def coverage_for_day(
    times_by_pool: dict[PoolKey, list[datetime]], day: date, slot_seconds: int, max_age_seconds: int,
    first_slot_after: dict[PoolKey, datetime] | None = None,
) -> tuple[int, int]:
    """(expected, covered) slots. With `first_slot_after`, a pool counts only from the slot ending at or after the
    time it entered the universe, so a token pinned at 18:00 is not "uncovered" from 00:00."""
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    slots = 86400 // slot_seconds
    expected = covered = 0
    for key, times in times_by_pool.items():
        entered = first_slot_after.get(key) if first_slot_after else None
        for index in range(1, slots + 1):
            end = start + timedelta(seconds=slot_seconds * index)
            if entered is not None and end < entered:
                continue
            expected += 1
            position = bisect_right(times, end) - 1
            if position >= 0 and (end - times[position]).total_seconds() <= max_age_seconds:
                covered += 1
    return expected, covered
