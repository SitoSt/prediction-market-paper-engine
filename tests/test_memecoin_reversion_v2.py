from decimal import Decimal

from slot_helpers import BASE, at_slot, history

from prediction_engine.memecoin.strategies_v2 import DipReversion


def universe(_at):
    return frozenset({"MintA"})


def fired_after(snapshots):
    strategy = DipReversion(universe=universe)
    for snapshot in snapshots:
        strategy.on_snapshot(snapshot, [])
    return strategy, [record.slot - BASE for record in strategy.signals]


def test_a_ten_percent_drop_in_twelve_slots_fires_once():
    strategy, slots = fired_after(history(range(312)) + [at_slot(312, price="0.90"), at_slot(313, price="0.85")])
    assert slots == [312]                            # 313 still below the line: not a crossing
    record = strategy.signals[0]
    assert record.return_12 == Decimal("-0.10") and record.liquidity_12_ago_usd == Decimal(100000)
    assert record.max_24h_usd == Decimal("1.00") and record.signal_id == f"dip_reversion|MintA|{BASE + 312}"


def test_a_smaller_drop_does_not_fire():
    assert fired_after(history(range(312)) + [at_slot(312, price="0.9001")])[1] == []


def test_a_liquidity_pull_is_not_a_reversion():
    pulled = fired_after(history(range(312)) + [at_slot(312, price="0.80", liquidity="49999")])[1]
    half = fired_after(history(range(312)) + [at_slot(312, price="0.80", liquidity="50000")])[1]
    assert pulled == [] and half == [312]


def test_an_unobserved_slot_twelve_back_means_no_signal():
    snaps = history([k for k in range(312) if k != 300]) + [at_slot(312, price="0.80")]
    assert fired_after(snaps)[1] == []


def test_the_same_warm_up_applies():
    assert fired_after(history(range(25, 312)) + [at_slot(312, price="0.50")])[1] == []


def test_the_ten_percent_line_is_exact_without_division_rounding():
    base = history(range(312), price="3")
    on_line = fired_after(base + [at_slot(312, price="2.7")])[1]
    just_above = fired_after(base + [at_slot(312, price="2.70000000000000000000000000000000001")])[1]
    just_below = fired_after(base + [at_slot(312, price="2.69999999999999999999999999999999999")])[1]
    assert on_line == [312] and just_below == [312]
    assert just_above == []                          # -9.99...% must not round onto the line
