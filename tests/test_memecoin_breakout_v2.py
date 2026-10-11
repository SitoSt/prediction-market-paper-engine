from decimal import Decimal

from memecoin_helpers import make_snapshot
from slot_helpers import BASE, at_slot, history

from prediction_engine.memecoin.slots import slot_start
from prediction_engine.memecoin.strategies_v2 import Breakout24h
from prediction_engine.memecoin.strategy import Enter


def universe(_at):
    return frozenset({"MintA"})


def run(strategy, snapshots):
    return [strategy.on_snapshot(snapshot, []) for snapshot in snapshots]


def fired(strategy):
    return [record.slot - BASE for record in strategy.signals]


TAIL = [
    at_slot(300, price="1.02"), at_slot(301, price="1.05"), at_slot(302, price="1.00"), at_slot(303, price="1.10"),
]


def test_fires_only_on_the_crossing():
    strategy = Breakout24h(universe=universe)
    actions = run(strategy, history(range(300)) + TAIL)
    assert fired(strategy) == [300, 303]             # 301 stays above the line: no new signal
    assert actions[300] == [Enter(Decimal(0), "breakout_24h")]
    assert all(isinstance(a, Enter) for batch in actions for a in batch)


def test_the_record_carries_the_council_fields():
    strategy = Breakout24h(universe=universe, sol_usd=lambda _s: Decimal(150))
    run(strategy, history(range(300)) + TAIL[:1])
    record = strategy.signals[0]
    assert record.signal_id == f"breakout_24h|MintA|{BASE + 300}"
    assert (record.strategy, record.strategy_version, record.reason) == ("breakout_24h", "1", "breakout_24h")
    assert record.price_usd == Decimal("1.02") and record.max_24h_usd == Decimal("1.00")
    assert record.return_12 == Decimal("0.02") and record.liquidity_12_ago_usd == Decimal(100000)
    assert record.price_sol == Decimal("1.02") / Decimal(150)
    assert (record.observed_slots, record.max_gap_slots, record.anchored, record.warm) == (288, 0, True, True)
    assert record.universe_size == 1 and record.pool_changed is False and record.h24_change_pct is None
    assert record.decided_at == at_slot(300).received_timestamp and record.pool_address == "pool-1"
    assert record.seed is None and record.draw is None


def test_repeats_inside_a_slot_change_nothing():
    noisy = []
    for snapshot in history(range(300)) + TAIL:
        k = round((snapshot.received_timestamp - at_slot(0).received_timestamp).total_seconds()) // 300
        noisy += [snapshot, at_slot(k, offset=30, price="3.00"), at_slot(k, offset=60, price="0.10")]
    strategy = Breakout24h(universe=universe)
    run(strategy, noisy)
    assert fired(strategy) == [300, 303]


def test_a_cold_coin_never_fires():
    strategy = Breakout24h(universe=universe)
    run(strategy, history(range(13, 300)) + [at_slot(300, price="2.00")])
    assert strategy.signals == []


def test_an_unobserved_previous_slot_counts_as_not_holding():
    strategy = Breakout24h(universe=universe)
    run(strategy, history(range(300)) + [at_slot(300, price="1.02"), at_slot(302, price="1.10")])
    assert fired(strategy) == [300, 302]


def test_outside_the_universe_history_continues_but_nothing_fires():
    def late(at):
        return frozenset({"MintA"}) if at >= slot_start(BASE + 301) else frozenset()

    strategy = Breakout24h(universe=late)
    run(strategy, history(range(300)) + TAIL)
    assert fired(strategy) == [303]                  # crossed at 300 while outside; 301 is not a crossing


def test_pool_change_is_recorded():
    strategy = Breakout24h(universe=universe)
    run(strategy, history(range(300)) + [at_slot(300, price="1.02", pool="pool-2")])
    assert strategy.signals[0].pool_changed is True and strategy.signals[0].pool_address == "pool-2"


def test_prime_never_fires_and_consumes_the_crossing():
    strategy = Breakout24h(universe=universe)
    strategy.prime(history(range(300)) + [at_slot(300, price="1.02")])
    assert strategy.signals == []
    assert strategy.on_snapshot(at_slot(301, price="1.05"), []) == []


def test_a_snapshot_without_a_mint_is_ignored_and_drain_empties():
    strategy = Breakout24h(universe=universe)
    assert strategy.on_snapshot(make_snapshot(at=0), []) == []
    run(strategy, history(range(300)) + TAIL[:1])
    assert len(strategy.drain_signals()) == 1 and strategy.signals == []


def test_a_failing_sol_usd_source_leaves_the_sol_price_empty_and_the_signal_intact():
    def no_price_yet(_snapshot):
        raise LookupError("no SOL/USD price yet")

    strategy = Breakout24h(universe=universe, sol_usd=no_price_yet)
    actions = run(strategy, history(range(300)) + TAIL[:1])
    record = strategy.signals[0]
    assert record.price_sol is None and record.price_usd == Decimal("1.02")
    assert [isinstance(a, Enter) for a in actions[-1]] == [True]
