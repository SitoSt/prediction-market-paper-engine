from decimal import Decimal

from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.agents import RulesProvider, Verdict
from prediction_engine.memecoin.strategy import momentum_entry_ok

S = MemecoinSettings()


def with_fdv(snapshot, fdv):
    return snapshot.model_copy(update={"fdv_usd": fdv})


def test_clean_pool_has_only_the_base_risk_and_a_momentum_entry():
    verdict = RulesProvider(S).judge(make_snapshot(buys=9, sells=3, change="10"))
    assert verdict == Verdict(rug_risk=Decimal("0.05"), enter=Decimal(1))


def test_each_risk_factor_adds_its_weight():
    provider = RulesProvider(S)
    base = make_snapshot()
    assert provider.judge(make_snapshot(liquidity="6000")).rug_risk == Decimal("0.30")      # < 10k
    assert provider.judge(make_snapshot(liquidity="15000")).rug_risk == Decimal("0.15")     # < 20k
    assert provider.judge(make_snapshot(created_ago=400)).rug_risk == Decimal("0.20")       # age < 600 s
    assert provider.judge(make_snapshot(buys=2, sells=5)).rug_risk == Decimal("0.25")       # sells > buys
    assert provider.judge(make_snapshot(change="150")).rug_risk == Decimal("0.20")          # already pumped
    assert provider.judge(with_fdv(base, Decimal(2_000_000))).rug_risk == Decimal("0.30")   # fdv/liq 100 > 50
    assert provider.judge(with_fdv(base, None)).rug_risk == Decimal("0.15")                 # unknown fdv


def test_risk_is_clipped_to_one():
    snapshot = with_fdv(
        make_snapshot(liquidity="6000", created_ago=400, buys=2, sells=5, change="150"), Decimal(2_000_000)
    )
    assert RulesProvider(S).judge(snapshot).rug_risk == Decimal(1)       # raw sum is 1.05


def test_zero_liquidity_does_not_crash_the_provider():
    verdict = RulesProvider(S).judge(make_snapshot(liquidity="0"))
    assert verdict.rug_risk == Decimal("0.55")      # 0.05 base + 0.25 (liquidity < 10k) + 0.25 (zero liquidity counts as thin)


def test_enter_probability_follows_the_momentum_band():
    provider = RulesProvider(S)
    assert provider.judge(make_snapshot(buys=9, sells=3, change="10")).enter == Decimal(1)
    assert provider.judge(make_snapshot(buys=4, sells=3, change="10")).enter == Decimal(0)
    assert provider.judge(make_snapshot(buys=9, sells=3, change="4.9")).enter == Decimal(0)


def test_momentum_entry_ok_matches_the_band_edges():
    assert momentum_entry_ok(make_snapshot(buys=9, sells=3, change="5"), S)
    assert momentum_entry_ok(make_snapshot(buys=9, sells=3, change="200"), S)
    assert not momentum_entry_ok(make_snapshot(buys=9, sells=3, change="200.1"), S)
