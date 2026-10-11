"""Daily coverage metric: share of (pool, slot) pairs with an observation fresh enough at the end of the slot."""

from __future__ import annotations

from bisect import bisect_right
from datetime import UTC, date, datetime, timedelta

PoolKey = tuple[str, str]


def coverage_for_day(
    times_by_pool: dict[PoolKey, list[datetime]], day: date, slot_seconds: int, max_age_seconds: int,
) -> tuple[int, int]:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    slots = 86400 // slot_seconds
    covered = 0
    for times in times_by_pool.values():
        for index in range(1, slots + 1):
            end = start + timedelta(seconds=slot_seconds * index)
            position = bisect_right(times, end) - 1
            if position >= 0 and (end - times[position]).total_seconds() <= max_age_seconds:
                covered += 1
    return len(times_by_pool) * slots, covered
