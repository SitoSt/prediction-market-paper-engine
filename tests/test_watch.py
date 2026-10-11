from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.http import RateLimitedError
from prediction_engine.memecoin.watch import (
    BATCH_CAPACITY,
    WSOL,
    RateBudget,
    RateGate,
    SolUsdTracker,
    WatchScheduler,
)

T0 = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def key(name):
    return ("solana", name)


def test_budget_spaces_requests_and_a_429_imposes_the_cooldown_not_retry_after():
    budget = RateBudget(per_minute=4, cooldown_seconds=60)
    assert budget.wait_seconds(at(0)) == 0
    budget.record(at(0))
    assert budget.wait_seconds(at(5)) == 10                 # 60/4 = 15 s spacing
    budget.penalize(at(20))
    assert budget.wait_seconds(at(21)) == 59                # cooldown 60 s from the 429, whatever retry-after said


@pytest.mark.asyncio
async def test_gate_records_requests_and_penalizes_on_429():
    class Http:
        async def get_any(self, url, *, headers=None):
            raise RateLimitedError(0)

    budget = RateBudget(4, 60)
    gate = RateGate(Http(), budget, lambda: at(100))
    with pytest.raises(RateLimitedError):
        await gate.get_any("u")
    assert budget.wait_seconds(at(101)) == 59


def test_open_positions_come_first_and_are_polled_every_30_seconds():
    scheduler = WatchScheduler(MemecoinSettings())
    scheduler.set_universe({key("u1"), key("u2")})
    batch = scheduler.next_batch(at(0), {key("held")})
    assert batch.has_open and batch.pools[0] == key("held") and set(batch.pools) == {key("held"), key("u1"), key("u2")}
    scheduler.mark_attempt(batch.pools, at(0))
    assert scheduler.next_batch(at(20), {key("held")}) is None              # nothing due yet
    later = scheduler.next_batch(at(31), {key("held")})
    assert later.pools == (key("held"),) and later.has_open                  # only the open pool is due at 30 s
    scheduler.mark_attempt(later.pools, at(31))
    assert set(scheduler.next_batch(at(301), {key("held")}).pools) == {key("held"), key("u1"), key("u2")}


def test_an_open_position_outside_the_universe_is_still_watched():
    scheduler = WatchScheduler(MemecoinSettings())
    scheduler.set_universe(set())                                           # token left the Jupiter list
    assert scheduler.next_batch(at(0), {key("held")}).pools == (key("held"),)


def test_a_pool_that_is_neither_open_nor_in_the_universe_is_not_watched():
    scheduler = WatchScheduler(MemecoinSettings())
    scheduler.set_universe({key("u1")})
    scheduler.mark_attempt([key("old")], at(0))
    assert scheduler.next_batch(at(1000), set()).pools == (key("u1"),)


def test_batches_hold_at_most_29_pools_oldest_first_and_open_always_included():
    scheduler = WatchScheduler(MemecoinSettings())
    universe = {key(f"u{i:02d}") for i in range(40)}
    scheduler.set_universe(universe)
    batch = scheduler.next_batch(at(0), {key("held")})
    assert len(batch.pools) == BATCH_CAPACITY and batch.pools[0] == key("held")
    scheduler.mark_attempt(batch.pools, at(0))
    second = scheduler.next_batch(at(1), {key("held")})
    assert not set(second.pools) & set(batch.pools[1:])                     # the 12 never-attempted pools go next


def test_scheduler_restores_attempt_times_after_a_restart():
    scheduler = WatchScheduler(MemecoinSettings())
    scheduler.set_universe({key("u1")})
    scheduler.mark_attempt([key("u1")], at(0))
    restored = WatchScheduler(MemecoinSettings())
    restored.set_universe({key("u1")})
    restored.restore({key("u1"): scheduler.watch(key("u1"))})
    assert restored.next_batch(at(10), set()) is None


def ref(price, seconds, token=WSOL):
    return make_snapshot(pool="ref", at=seconds, price=price, token=token)


def test_sol_usd_uses_the_latest_reference_at_or_before_the_snapshot():
    tracker = SolUsdTracker(timedelta(seconds=900))
    tracker.update(ref("100", 0))
    tracker.update(ref("110", 60))
    assert tracker(make_snapshot(at=30)) == Decimal(100)
    assert tracker(make_snapshot(at=60)) == Decimal(110)


def test_sol_usd_is_zero_when_unknown_or_stale():
    tracker = SolUsdTracker(timedelta(seconds=900))
    assert tracker(make_snapshot(at=0)) == Decimal(0)
    tracker.update(ref("100", 0))
    assert tracker(make_snapshot(at=901)) == Decimal(0)
    assert tracker(make_snapshot(at=-5)) == Decimal(0)                      # nothing before the snapshot


def test_an_inverted_or_foreign_reference_never_poisons_the_rate():
    tracker = SolUsdTracker(timedelta(seconds=900))
    tracker.update(ref("1.0", 0, token="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"))   # USDC as base: price ~1
    tracker.update(ref("1.0", 1, token=None))
    assert tracker(make_snapshot(at=5)) == Decimal(0)


def test_watches_accessor_returns_exactly_the_known_keys_and_creates_none():
    scheduler = WatchScheduler(MemecoinSettings())
    known = scheduler.watch(("solana", "a"))
    assert scheduler.watches([("solana", "a"), ("solana", "never-seen")]) == [known]
    assert scheduler.watches([("solana", "never-seen")]) == []


def test_a_failed_batch_is_retried_after_the_other_due_pools():
    scheduler = WatchScheduler(MemecoinSettings())
    scheduler.set_universe({key(f"u{i:02d}") for i in range(41)})
    first = scheduler.next_batch(at(0), set())
    scheduler.mark_failure(first.pools, at(0))
    second = scheduler.next_batch(at(5), set())
    assert not set(second.pools) & set(first.pools)                          # the 12 pools that did not fail go first
    assert len(second.pools) == 12


def test_a_failing_group_is_halved_until_the_bad_pool_is_alone():
    scheduler = WatchScheduler(MemecoinSettings())
    names = {f"u{i:02d}" for i in range(29)} | {"bad"}
    scheduler.set_universe({key(n) for n in names})
    answered: set[str] = set()
    now, requests = 0, 0
    while len(answered) < 29 and requests < 40:
        batch = scheduler.next_batch(at(now), set())
        if batch is None:
            now += 1
            continue
        requests += 1
        if key("bad") in batch.pools:
            scheduler.mark_failure(batch.pools, at(now))
        else:
            scheduler.mark_attempt(batch.pools, at(now))
            answered |= {pool for _, pool in batch.pools}
        now += 5
    assert answered == {n for n in names if n != "bad"} and requests <= 16     # a handful of halvings, not a loop


def test_an_open_pool_that_failed_with_a_universe_pool_is_retried_without_it():
    scheduler = WatchScheduler(MemecoinSettings())
    scheduler.set_universe({key("bad")})
    batch = scheduler.next_batch(at(0), {key("held")})
    assert set(batch.pools) == {key("held"), key("bad")}
    scheduler.mark_failure(batch.pools, at(0))
    retry = scheduler.next_batch(at(5), {key("held")})
    assert retry.pools == (key("held"),) and retry.has_open


def test_a_success_clears_the_failure_so_the_pool_rejoins_normal_batches():
    scheduler = WatchScheduler(MemecoinSettings())
    scheduler.set_universe({key("a"), key("b")})
    batch = scheduler.next_batch(at(0), set())
    scheduler.mark_failure(batch.pools, at(0))
    assert len(scheduler.next_batch(at(5), set()).pools) == 1
    scheduler.mark_attempt([key("a")], at(5))
    scheduler.mark_attempt([key("b")], at(5))
    assert len(scheduler.next_batch(at(400), set()).pools) == 2


@pytest.mark.parametrize("price, kept", [("1", True), ("100000", True), ("0.99", False), ("100001", False),
                                          ("0.0001", False), ("1000000000", False)])
def test_the_tracker_keeps_only_a_plausible_sol_price(price, kept):
    tracker = SolUsdTracker(timedelta(seconds=900))
    assert tracker.update(ref(price, 0)) is kept
    assert tracker(make_snapshot(at=1)) == (Decimal(price) if kept else Decimal(0))


def test_penalize_and_record_never_shorten_a_pending_wait():
    budget = RateBudget(per_minute=60, cooldown_seconds=60)
    budget.penalize(at(0))
    budget.record(at(5))                                    # a stray request must not cut the 429 cooldown short
    assert budget.wait_seconds(at(6)) == 54
    budget.penalize(at(10))                                 # a later 429 extends it
    assert budget.wait_seconds(at(11)) == 59
    budget.penalize(at(5))                                  # an older timestamp cannot shorten it
    assert budget.wait_seconds(at(11)) == 59
    spaced = RateBudget(per_minute=60, cooldown_seconds=60)
    spaced.record(at(0))
    spaced.record(at(100))                                  # after the wait has passed, the new spacing applies
    assert spaced.wait_seconds(at(100)) == 1
