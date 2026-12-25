"""Daily feed coverage: read from `feed_coverage` with plain SQL, and the R12 rule for days that cannot be trusted."""

from datetime import date
from decimal import Decimal

from edge_pair_helpers import END, pair_input
from slot_helpers import BASE

from prediction_engine.memecoin.edge.coverage import (
    DayCoverage,
    coverage_table,
    day_problem,
    filter_by_coverage,
    read_feed_coverage,
)
from prediction_engine.memecoin.edge.stats import classify_pairs
from prediction_engine.memecoin.slots import slot_start
from prediction_engine.storage import Database

D = Decimal


def stored(db, rows):
    for day, expected, covered, pools in rows:
        db.connection.execute(
            "INSERT INTO feed_coverage(day, expected, covered, pools, computed_at) VALUES (?, ?, ?, ?, ?)",
            (day, expected, covered, pools, "2026-10-20T00:00:00+00:00"))


def test_the_rows_are_read_with_their_dates_in_order(tmp_path):
    db = Database.open(tmp_path / "feed.db")
    stored(db, [("2026-10-11", 100, 95, 4), ("2026-10-09", 200, 100, 5)])
    found = read_feed_coverage(db)
    assert list(found) == [date(2026, 10, 9), date(2026, 10, 11)]
    assert found[date(2026, 10, 11)] == DayCoverage(date(2026, 10, 11), 100, 95, 4)


def test_a_day_needs_ninety_percent_by_an_integer_comparison():
    ok = DayCoverage(date(2026, 10, 9), 1000, 900, 3)               # exactly 90 %: counts
    assert day_problem(ok) is None
    assert day_problem(DayCoverage(date(2026, 10, 9), 1000, 899, 3)) == "low_coverage"
    assert day_problem(DayCoverage(date(2026, 10, 9), 0, 0, 0)) == "low_coverage"      # expected 0: excluded, never divided
    assert day_problem(None) == "no_coverage_row"


def day_pairs(*days_and_mints):
    """One valid pair per (day offset, mint), the signal slot being on that UTC day."""
    inputs = []
    for offset, mint in days_and_mints:
        slot = BASE + 288 * offset + 6
        inputs.append(pair_input(mint, slot=slot))
    return classify_pairs(inputs, end_at=END), [slot_start(BASE + 288 * o + 6).date() for o, _ in days_and_mints]


def test_pairs_on_days_without_row_or_with_low_coverage_are_dropped_and_counted():
    pairs, days = day_pairs((0, "a"), (0, "b"), (1, "c"), (2, "d"))
    coverage = {days[0]: DayCoverage(days[0], 100, 95, 3), days[2]: DayCoverage(days[2], 100, 50, 3)}
    result = filter_by_coverage(pairs, coverage)
    assert [p.entry.record.mint for p in result.pairs] == ["a", "b"]
    assert dict(result.excluded_days) == {days[2]: "low_coverage", days[3]: "no_coverage_row"}
    assert dict(result.excluded_pairs) == {"low_coverage": 1, "no_coverage_row": 1}


def test_only_valid_pairs_are_kept_and_counted():
    pairs, days = day_pairs((0, "a"))
    bad = classify_pairs([pair_input("z", slot=BASE + 6, signal=None, status="thin_universe", shadows=0)], end_at=END)
    result = filter_by_coverage([*pairs, *bad], {days[0]: DayCoverage(days[0], 10, 10, 1)})
    assert [p.entry.record.mint for p in result.pairs] == ["a"] and not result.excluded_days


def test_the_table_lists_every_day_with_its_ratio_and_status():
    cov = {date(2026, 10, 9): DayCoverage(date(2026, 10, 9), 300, 297, 4),
           date(2026, 10, 10): DayCoverage(date(2026, 10, 10), 0, 0, 0)}
    table = coverage_table(cov)
    assert table == [
        {"day": "2026-10-09", "expected": 300, "covered": 297, "pools": 4, "ratio": "0.990000", "status": "ok"},
        {"day": "2026-10-10", "expected": 0, "covered": 0, "pools": 0, "ratio": None, "status": "low_coverage"},
    ]
