"""Daily feed coverage for the evaluation (plan D, resolution R12).

Contract: `feed_coverage` (one row per past UTC day, written once by the feed) is read with plain SQL. A day counts only
with covered / expected >= 90 % (compared as integers: covered * 100 >= 90 * expected). A day with no row, or with
`expected == 0`, or below 90 % is excluded from every deciding number and counted (`no_coverage_row`, `low_coverage`).
Read-only: it never writes to the database it is given.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from prediction_engine.storage import Database

from .stats import CTX, SignalPair

MIN_COVERAGE_PERCENT = 90
RATIO_PLACES = Decimal("0.000001")


@dataclass(frozen=True)
class DayCoverage:
    day: date
    expected: int                      # (pool, slot) pairs expected that day
    covered: int                       # with a fresh row at the end of the slot
    pools: int


@dataclass(frozen=True)
class CoverageFilter:
    pairs: tuple[SignalPair, ...]                    # the valid pairs that sit on a trusted day
    excluded_days: tuple[tuple[date, str], ...]      # (day, reason) of the days with valid pairs that were dropped
    excluded_pairs: tuple[tuple[str, int], ...]      # (reason, valid pairs dropped), sorted by reason


def read_feed_coverage(database: Database) -> dict[date, DayCoverage]:
    rows = database.connection.execute("SELECT day, expected, covered, pools FROM feed_coverage ORDER BY day").fetchall()
    return {date.fromisoformat(r[0]): DayCoverage(date.fromisoformat(r[0]), int(r[1]), int(r[2]), int(r[3]))
            for r in rows}


def day_problem(coverage: DayCoverage | None) -> str | None:
    """None when the day can be trusted, else `no_coverage_row` or `low_coverage`."""
    if coverage is None:
        return "no_coverage_row"
    if coverage.expected <= 0 or coverage.covered * 100 < MIN_COVERAGE_PERCENT * coverage.expected:
        return "low_coverage"
    return None


def filter_by_coverage(pairs: Sequence[SignalPair], coverage: Mapping[date, DayCoverage]) -> CoverageFilter:
    kept: list[SignalPair] = []
    days: dict[date, str] = {}
    dropped: Counter[str] = Counter()
    for pair in pairs:
        if pair.state != "valid":
            continue
        problem = day_problem(coverage.get(pair.entry.day))
        if problem is None:
            kept.append(pair)
        else:
            days[pair.entry.day] = problem
            dropped[problem] += 1
    return CoverageFilter(tuple(kept), tuple(sorted(days.items())), tuple(sorted(dropped.items())))


def on_trusted_days(pairs: Sequence[SignalPair], coverage: Mapping[date, DayCoverage]) -> list[SignalPair]:
    """The pairs of any state on a trusted day: what the exclusion rates of both arms are judged on."""
    return [pair for pair in pairs if day_problem(coverage.get(pair.entry.day)) is None]


def coverage_table(coverage: Mapping[date, DayCoverage]) -> list[dict[str, object]]:
    """Every stored day as report rows (Decimal as text)."""
    table: list[dict[str, object]] = []
    for day in sorted(coverage):
        row = coverage[day]
        ratio = None if row.expected <= 0 else str(CTX.divide(Decimal(row.covered), Decimal(row.expected)).quantize(RATIO_PLACES))
        table.append({"day": day.isoformat(), "expected": row.expected, "covered": row.covered, "pools": row.pools,
                      "ratio": ratio, "status": day_problem(row) or "ok"})
    return table
