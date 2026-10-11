from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.strategies import (
    STRATEGY_NAMES,
    V2_STRATEGY_NAMES,
    NewPoolMomentum,
    NoTrade,
    RandomEligible,
    build_strategy,
    build_strategy_v2,
)
from prediction_engine.memecoin.strategy import (
    Enter,
    Exit,
    OpenPosition,
    exit_reason,
    is_eligible,
)

S = MemecoinSettings()


def position(entry="0.01", opened_at=NOW, exit_pending=False):
    return OpenPosition(
        position_id="p1", network="solana", pool_address="pool-1", quantity=Decimal(1000),
        cost_usd=Decimal(10), entry_price_usd=Decimal(entry), opened_at=opened_at, exit_pending=exit_pending,
    )


def test_eligibility_boundaries_are_inclusive():
    assert is_eligible(make_snapshot(liquidity="5000", created_ago=300), S)
    assert is_eligible(make_snapshot(liquidity="5000", created_ago=3600), S)
    assert not is_eligible(make_snapshot(liquidity="4999.99", created_ago=600), S)
    assert not is_eligible(make_snapshot(liquidity="9000", created_ago=299), S)
    assert not is_eligible(make_snapshot(liquidity="9000", created_ago=3601), S)


def test_momentum_enters_on_buy_pressure_inside_the_price_band():
    actions = NewPoolMomentum(S).on_snapshot(make_snapshot(buys=9, sells=3, change="10"), [])
    assert actions == [Enter(Decimal(10), "momentum")]


@pytest.mark.parametrize(
    "overrides",
    [
        {"buys": 4, "sells": 3},          # ratio 1.33 < 1.5
        {"change": "4.9"},                 # below the band
        {"change": "200.1"},               # above the band
        {"liquidity": "100"},              # ineligible pool
        {"created_ago": 60},               # too young
    ],
)
def test_momentum_stays_out_when_a_condition_fails(overrides):
    fields = {"buys": 9, "sells": 3, "change": "10"} | overrides
    assert NewPoolMomentum(S).on_snapshot(make_snapshot(**fields), []) == []


def test_momentum_treats_zero_sells_as_one():
    assert NewPoolMomentum(S).on_snapshot(make_snapshot(buys=2, sells=0, change="10"), []) == [Enter(Decimal(10), "momentum")]
    assert NewPoolMomentum(S).on_snapshot(make_snapshot(buys=1, sells=0, change="10"), []) == []


def test_no_new_entry_while_a_position_is_held_in_the_pool():
    assert NewPoolMomentum(S).on_snapshot(make_snapshot(buys=9, sells=3), [position()]) == []


def test_exit_reasons():
    assert exit_reason(position("0.01"), make_snapshot(price="0.015"), S) == "take_profit"
    assert exit_reason(position("0.01"), make_snapshot(price="0.008"), S) == "stop_loss"
    assert exit_reason(position("0.01"), make_snapshot(price="0.0101", at=1800), S) == "max_hold"
    assert exit_reason(position("0.01"), make_snapshot(price="0.0101", at=1799), S) is None


def test_exit_is_requested_once_and_not_while_pending():
    strategy = NewPoolMomentum(S)
    snap = make_snapshot(price="0.02")
    assert strategy.on_snapshot(snap, [position()]) == [Exit("p1", "take_profit")]
    assert strategy.on_snapshot(snap, [position(exit_pending=True)]) == []


def test_random_eligible_is_deterministic_and_close_to_the_configured_probability():
    settings = MemecoinSettings(random_entry_probability=0.2, seed=3)
    strategy = RandomEligible(settings)
    hits = [bool(strategy.on_snapshot(make_snapshot(pool=f"p{i}"), [])) for i in range(2000)]
    again = [bool(RandomEligible(settings).on_snapshot(make_snapshot(pool=f"p{i}"), [])) for i in range(2000)]
    assert hits == again
    assert 0.16 < sum(hits) / len(hits) < 0.24


def test_random_eligible_ignores_ineligible_pools_and_shares_the_exits():
    strategy = RandomEligible(MemecoinSettings(random_entry_probability=1.0))
    assert strategy.on_snapshot(make_snapshot(liquidity="10"), []) == []
    assert strategy.on_snapshot(make_snapshot(), []) == [Enter(Decimal(10), "random")]
    assert strategy.on_snapshot(make_snapshot(price="0.02"), [position()]) == [Exit("p1", "take_profit")]


def test_random_draw_changes_with_the_snapshot_time():
    strategy = RandomEligible(MemecoinSettings(random_entry_probability=0.5))
    draws = [bool(strategy.on_snapshot(make_snapshot(at=i), [])) for i in range(200)]
    assert 0 < sum(draws) < 200


def test_no_trade_never_acts():
    assert NoTrade(S).on_snapshot(make_snapshot(buys=50, sells=0), []) == []
    assert NoTrade(S).on_snapshot(make_snapshot(price="0.5"), [position()]) == []


def test_registry():
    assert set(STRATEGY_NAMES) == {"new_pool_momentum", "random_eligible", "no_trade", "agent_gated_rules"}
    for name in STRATEGY_NAMES:
        strategy = build_strategy(name, S)
        assert strategy.name == name and strategy.version
    with pytest.raises(ValueError, match="unknown meme coin strategy"):
        build_strategy("moon", S)


def test_hold_time_uses_snapshot_receipt_time_not_the_wall_clock():
    opened = NOW - timedelta(days=30)
    assert exit_reason(position(opened_at=opened), make_snapshot(price="0.0101"), S) == "max_hold"


def no_universe(_at):
    return frozenset()


def test_v2_registry_names_and_build():
    assert V2_STRATEGY_NAMES == ("breakout_24h", "dip_reversion", "random_eligible_v2", "no_trade")
    assert not {"new_pool_momentum", "agent_gated_rules", "random_eligible"} & set(V2_STRATEGY_NAMES)
    settings = MemecoinSettings(v2_null_seed=7)
    for name in V2_STRATEGY_NAMES:
        strategy = build_strategy_v2(name, settings, universe=no_universe)
        assert strategy.name == name and strategy.version and strategy.drain_signals() == []
    with pytest.raises(ValueError, match="unknown v2 strategy"):
        build_strategy_v2("new_pool_momentum", settings, universe=no_universe)


def test_the_v2_null_needs_an_explicit_seed():
    assert MemecoinSettings().v2_null_seed is None
    with pytest.raises(ValueError, match="v2_null_seed"):
        build_strategy_v2("random_eligible_v2", MemecoinSettings(), universe=no_universe)


def test_v1_registry_does_not_know_v2_names():
    with pytest.raises(ValueError, match="unknown meme coin strategy"):
        build_strategy("breakout_24h", S)
