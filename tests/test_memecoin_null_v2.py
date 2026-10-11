import hashlib

from slot_helpers import BASE, history

from prediction_engine.memecoin.strategies_v2 import (
    NoTradeV2,
    RandomEligibleV2,
    null_draw,
    null_selected,
)


def universe(_at):
    return frozenset({"MintA"})


def nobody(_at):
    return frozenset()


def test_the_draw_is_the_council_formula_with_eight_bytes():
    expected = int.from_bytes(hashlib.sha256(b"42|random_eligible-v2|MintA|123").digest()[:8], "big")
    assert null_draw(42, "MintA", 123) == expected


def test_the_threshold_is_exact():
    limit = 2**64 // 2016 + 1                        # smallest draw with draw / 2^64 >= 1/2016
    assert null_selected(limit - 1) and not null_selected(limit)


def test_the_rate_is_about_one_in_2016():
    hits = sum(null_selected(null_draw(5, f"Mint{m}", slot)) for m in range(100) for slot in range(2016))
    assert 60 <= hits <= 140                         # expected 100


def seed_selecting(slot):
    return next(seed for seed in range(1_000_000) if null_selected(null_draw(seed, "MintA", slot)))


def test_enters_on_a_selected_warm_slot_and_records_seed_and_draw():
    seed = seed_selecting(BASE + 300)
    strategy = RandomEligibleV2(seed=seed, universe=universe)
    for snapshot in history(range(301)):
        strategy.on_snapshot(snapshot, [])
    record = strategy.signals[-1]
    assert record.slot == BASE + 300 and record.seed == seed
    assert record.draw == null_draw(seed, "MintA", BASE + 300)
    assert record.reason == "random_eligible_v2"


def test_needs_coverage_and_the_universe():
    seed = seed_selecting(BASE + 300)
    cold = RandomEligibleV2(seed=seed, universe=universe)
    outside = RandomEligibleV2(seed=seed, universe=nobody)
    for snapshot in history(range(13, 301)):
        cold.on_snapshot(snapshot, [])
    for snapshot in history(range(301)):
        outside.on_snapshot(snapshot, [])
    assert all(r.slot != BASE + 300 for r in cold.signals) and outside.signals == []


def test_no_trade_v2_never_acts():
    strategy = NoTradeV2(universe=universe)
    strategy.prime(history(range(3)))
    assert all(strategy.on_snapshot(s, []) == [] for s in history(range(400)))
    assert strategy.drain_signals() == [] and strategy.name == "no_trade"
