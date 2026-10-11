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


def test_a_pool_is_expected_only_from_the_slot_where_it_entered_the_universe():
    key = ("solana", "P")
    entered = START + timedelta(hours=18)
    times = {key: [entered + timedelta(seconds=300 * i) for i in range(73)]}
    assert coverage_for_day(times, DAY, 300, 600, {key: entered}) == (73, 73)
    assert coverage_for_day(times, DAY, 300, 600) == (288, 73)                  # without the dict nothing changes


def test_entering_mid_slot_counts_from_the_slot_that_ends_after_the_entry():
    key = ("solana", "P")
    entered = START + timedelta(hours=23, minutes=58)
    assert coverage_for_day({key: []}, DAY, 300, 600, {key: entered}) == (1, 0)


def test_a_pool_that_entered_before_the_day_or_is_missing_from_the_dict_counts_the_whole_day():
    a, b = ("solana", "A"), ("solana", "B")
    times = {a: [], b: []}
    assert coverage_for_day(times, DAY, 300, 600, {a: START - timedelta(days=3)}) == (576, 0)


def test_a_pool_that_entered_after_the_day_is_not_expected_at_all():
    key = ("solana", "P")
    assert coverage_for_day({key: []}, DAY, 300, 600, {key: START + timedelta(days=1, minutes=1)}) == (0, 0)
