"""Shadow choice: a pure function of (seed, signal, universe, grid), ordered by a hash, never by arrival order."""

import random
from datetime import timedelta
from decimal import Decimal

from slot_helpers import BASE, at_slot, history

from prediction_engine.memecoin.edge.shadows import (
    ShadowPick,
    pick_shadows,
    shadow_sort_key,
)
from prediction_engine.memecoin.slots import SlotGrid, slot_start
from prediction_engine.memecoin.strategies_v2 import SignalRecord

SEED = 20261012
S = BASE + 300                                                   # the signal slot; k is relative to NOW, BASE + k absolute


def record(mint="mintY", strategy="breakout_24h", slot=S):
    return SignalRecord(
        signal_id=f"{strategy}|{mint}|{slot}", strategy=strategy, strategy_version="1", reason=strategy, mint=mint,
        pool_address="poolY", pool_changed=False, slot=slot, decided_at=slot_start(slot) + timedelta(seconds=1),
        price_usd=Decimal("1.03"), price_sol=None, max_24h_usd=Decimal(1), return_12=None, liquidity_usd=Decimal(1),
        liquidity_12_ago_usd=None, h1_change_pct=None, h24_change_pct=None, observed_slots=300, max_gap_slots=0,
        anchored=True, warm=True, universe_size=0)


def grid_of(mints, *, slots=None):
    """A grid where every `mints` entry was observed in `slots` (k relative to NOW), pool `pool-<mint>`."""
    grid = SlotGrid()
    for mint in mints:
        for snapshot in history(range(301) if slots is None else slots, mint=mint, pool=f"pool-{mint}"):
            grid.observe(snapshot)
    return grid


def test_the_sort_key_is_the_documented_hash():
    assert shadow_sort_key(SEED, "breakout_24h", "mintY", 5972124, "mintC1") == (
        "53f74d83710119024a05301b139913d6ae538b693660f8a2ef917a9566f41e74")
    assert shadow_sort_key(SEED, "dip_reversion", "mintY", 5972124, "mintC1") != shadow_sort_key(
        SEED, "breakout_24h", "mintY", 5972124, "mintC1")


def test_the_first_k_by_hash_are_picked_with_their_rank_and_pool():
    candidates = [f"mintC{i}" for i in range(25)]
    grid = grid_of(["mintY", *candidates])
    status, picks, n = pick_shadows(SEED, record(), frozenset({"mintY", *candidates}), grid)
    assert (status, n, len(picks)) == ("ok", 25, 20)
    expected = sorted(candidates, key=lambda m: (shadow_sort_key(SEED, "breakout_24h", "mintY", S, m), m))[:20]
    assert [p.mint for p in picks] == expected and [p.rank for p in picks] == list(range(20))
    assert all(p.pool_address == f"pool-{p.mint}" and p.sort_key == shadow_sort_key(SEED, "breakout_24h", "mintY", S, p.mint)
               for p in picks)
    assert isinstance(picks[0], ShadowPick) and "mintY" not in {p.mint for p in picks}


def test_the_pick_does_not_depend_on_the_order_the_universe_is_iterated():
    candidates = [f"mintC{i}" for i in range(14)]
    grid = grid_of(["mintY", *candidates])
    outcomes = []
    for trial in range(5):
        shuffled = ["mintY", *candidates]
        random.Random(trial).shuffle(shuffled)
        outcomes.append(pick_shadows(SEED, record(), set(shuffled), grid))
    assert all(outcome == outcomes[0] for outcome in outcomes)


def test_a_different_seed_strategy_or_signal_gives_another_order():
    candidates = [f"mintC{i}" for i in range(14)]
    grid = grid_of(["mintY", *candidates])
    universe = frozenset({"mintY", *candidates})
    base = [p.mint for p in pick_shadows(SEED, record(), universe, grid)[1]]
    assert base != [p.mint for p in pick_shadows(SEED + 1, record(), universe, grid)[1]]
    assert base != [p.mint for p in pick_shadows(SEED, record(strategy="dip_reversion"), universe, grid)[1]]


def test_thin_universe_below_ten_candidates_and_ok_from_ten_to_nineteen():
    for count, expected in ((9, "thin_universe"), (10, "ok"), (19, "ok")):
        candidates = [f"mintC{i}" for i in range(count)]
        grid = grid_of(["mintY", *candidates])
        status, picks, n = pick_shadows(SEED, record(), frozenset({"mintY", *candidates}), grid)
        assert (status, n) == (expected, count)
        assert len(picks) == (0 if expected == "thin_universe" else count)


def test_candidates_need_a_row_in_the_slot_and_a_warm_window():
    good = [f"mintC{i}" for i in range(10)]
    grid = grid_of(["mintY", *good])
    for snapshot in history(range(250), mint="mintCold", pool="pool-mintCold"):          # not warm: too few slots
        grid.observe(snapshot)
    for snapshot in history(range(300), mint="mintLate", pool="pool-mintLate"):          # warm but no row in slot S
        grid.observe(snapshot)
    universe = frozenset({"mintY", "mintCold", "mintLate", "mintGone", *good})           # mintGone: never observed
    status, picks, n = pick_shadows(SEED, record(), universe, grid)
    assert (status, n) == ("ok", 10) and {p.mint for p in picks} == set(good)


def test_a_candidate_that_already_saw_slot_s_plus_2_has_lost_its_anchor():
    """Why the choice is deferred: the grid forgets slot s-300 when a mint observes s+2."""
    candidates = [f"mintC{i}" for i in range(10)]
    grid = grid_of(["mintY", *candidates])
    slots_x = [0, *range(13, 301)]                                       # anchor only at slot 0 (k), window gap of 1
    for snapshot in history(slots_x, mint="mintX", pool="pool-mintX"):
        grid.observe(snapshot)
    universe = frozenset({"mintY", "mintX", *candidates})
    assert pick_shadows(SEED, record(), universe, grid)[2] == 11
    grid.observe(at_slot(302, mint="mintX", pool="pool-mintX"))
    assert pick_shadows(SEED, record(), universe, grid)[2] == 10         # X is no longer warm at S
