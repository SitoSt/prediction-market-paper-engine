from datetime import UTC, date, datetime, timedelta

from prediction_engine.memecoin.coverage import coverage_for_day

DAY = date(2026, 10, 10)
START = datetime(2026, 10, 10, tzinfo=UTC)


def test_full_coverage_when_a_snapshot_always_precedes_each_slot():
    times = {("solana", "P"): [START + timedelta(seconds=300 * i) for i in range(288)]}
    assert coverage_for_day(times, DAY, 300, 600) == (288, 288)


def test_a_gap_longer_than_the_max_age_is_uncovered():
    times = {("solana", "P"): [START + timedelta(seconds=300 * i) for i in range(144)]}        # only the first half day
    expected, covered = coverage_for_day(times, DAY, 300, 600)
    assert expected == 288 and 144 <= covered <= 146


def test_a_pool_never_seen_counts_as_fully_uncovered():
    assert coverage_for_day({("solana", "P"): []}, DAY, 300, 600) == (288, 0)


def test_no_pools_means_nothing_expected():
    assert coverage_for_day({}, DAY, 300, 600) == (0, 0)
