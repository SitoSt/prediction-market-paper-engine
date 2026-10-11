from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, make_snapshot, raw_item

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.agents import ProviderError, RulesProvider, Verdict
from prediction_engine.memecoin.replay import run_in_memory
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.memecoin.strategies import (
    STRATEGY_NAMES,
    AgentGated,
    NewPoolMomentum,
    build_strategy,
)
from prediction_engine.memecoin.strategy import (
    Enter,
    Exit,
    OpenPosition,
    momentum_entry_ok,
)
from prediction_engine.storage import Database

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


class StubProvider:
    name = "stub"
    version = "9"

    def __init__(self, verdict=None, error=None):
        self.verdict, self.error, self.calls = verdict, error, 0

    def judge(self, snapshot):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.verdict


def held(exit_pending=False):
    return OpenPosition(
        position_id="p1", network="solana", pool_address="pool-1", quantity=Decimal(1000),
        cost_usd=Decimal(10), entry_price_usd=Decimal("0.01"), opened_at=NOW, exit_pending=exit_pending,
    )


def test_identity_includes_the_provider():
    strategy = AgentGated(S, StubProvider(Verdict(Decimal(0), Decimal(1))))
    assert (strategy.name, strategy.version) == ("agent_gated_stub", "1+9")


def test_enters_when_the_verdict_passes_both_thresholds():
    provider = StubProvider(Verdict(Decimal("0.2"), Decimal("0.9")))
    assert AgentGated(S, provider).on_snapshot(make_snapshot(), []) == [Enter(Decimal(10), "agent_gated")]


def test_thresholds_are_inclusive():
    boundary = Verdict(rug_risk=Decimal("0.35"), enter=Decimal("0.5"))
    assert AgentGated(S, StubProvider(boundary)).on_snapshot(make_snapshot(), []) != []
    assert AgentGated(S, StubProvider(Verdict(Decimal("0.36"), Decimal(1)))).on_snapshot(make_snapshot(), []) == []
    assert AgentGated(S, StubProvider(Verdict(Decimal(0), Decimal("0.49")))).on_snapshot(make_snapshot(), []) == []


def test_provider_error_means_no_entry_and_no_crash():
    provider = StubProvider(error=ProviderError("timeout"))
    assert AgentGated(S, provider).on_snapshot(make_snapshot(), []) == []
    assert provider.calls == 1


def test_unexpected_exceptions_are_not_swallowed():
    with pytest.raises(ZeroDivisionError):
        AgentGated(S, StubProvider(error=ZeroDivisionError())).on_snapshot(make_snapshot(), [])


def test_ineligible_pool_does_not_call_the_provider():
    provider = StubProvider(Verdict(Decimal(0), Decimal(1)))
    assert AgentGated(S, provider).on_snapshot(make_snapshot(liquidity="100"), []) == []
    assert provider.calls == 0


def test_held_position_only_exits_and_does_not_call_the_provider():
    provider = StubProvider(Verdict(Decimal(0), Decimal(1)))
    strategy = AgentGated(S, provider)
    assert strategy.on_snapshot(make_snapshot(price="0.02"), [held()]) == [Exit("p1", "take_profit")]
    assert strategy.on_snapshot(make_snapshot(price="0.02"), [held(exit_pending=True)]) == []
    assert provider.calls == 0


def test_rules_gate_blocks_a_risky_pool_that_plain_momentum_would_buy():
    risky = make_snapshot(liquidity="6000", created_ago=400, buys=9, sells=3, change="10")   # risk 0.45
    assert NewPoolMomentum(S).on_snapshot(risky, []) == [Enter(Decimal(10), "momentum")]
    assert AgentGated(S, RulesProvider(S)).on_snapshot(risky, []) == []
    clean = make_snapshot(buys=9, sells=3, change="10")
    assert AgentGated(S, RulesProvider(S)).on_snapshot(clean, []) == [Enter(Decimal(10), "agent_gated")]


def test_agent_gated_rules_is_registered_and_round_trips_by_name():
    assert "agent_gated_rules" in STRATEGY_NAMES
    strategy = build_strategy("agent_gated_rules", S)
    assert strategy.name == "agent_gated_rules" and strategy.version == "1+1"


SIM = MemecoinSettings(rug_rate=0, max_slippage=0.5, max_open_positions=5)


def seeded(tmp_path, *, clean_liquidity="20000", risky_liquidity="6000"):
    database = Database.open(tmp_path / "m.db")
    repo = SnapshotRepository(database)
    for pool, liquidity, created in (
        ("clean", clean_liquidity, "2026-10-09T11:50:00Z"),     # age 600 s at NOW
        ("risky", risky_liquidity, "2026-10-09T11:53:20Z"),     # age 400 s at NOW
    ):
        for seconds, price in [(0, "0.01"), (10, "0.01"), (30, "0.02"), (60, "0.02")]:
            repo.append(
                "solana", pool, "geckoterminal", NOW + timedelta(seconds=seconds),
                raw_item(pool, price=price, liquidity=liquidity, created_at=created, buys=9, sells=3),
            )
    return database


def bought(trades):
    return sorted({t.pool_address for t in trades if t.side == "buy" and t.status == "filled"})


def test_gated_replay_skips_the_risky_pool_that_momentum_enters(tmp_path):
    database = seeded(tmp_path)
    start, end = NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    momentum = run_in_memory(SIM, "new_pool_momentum", database, start, end)
    gated = run_in_memory(SIM, "agent_gated_rules", database, start, end)
    assert bought(momentum) == ["clean", "risky"]
    assert bought(gated) == ["clean"]


def test_gated_replay_is_deterministic(tmp_path):
    database = seeded(tmp_path)
    start, end = NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    first = run_in_memory(SIM, "agent_gated_rules", database, start, end, run_id="r")
    second = run_in_memory(SIM, "agent_gated_rules", database, start, end, run_id="r")
    assert [t.model_dump() for t in first] == [t.model_dump() for t in second]
