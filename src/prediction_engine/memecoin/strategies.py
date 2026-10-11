"""Reference strategies. Experimental baselines, not recommendations: `random_eligible` is the null."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .agents import JudgmentProvider, ProviderError, RulesProvider
from .models import PoolSnapshot, usd
from .strategies_v2 import (
    Breakout24h,
    DipReversion,
    NoTradeV2,
    RandomEligibleV2,
    SolUsdSource,
    UniverseSource,
    V2Strategy,
)
from .strategy import (
    Action,
    Enter,
    MemeStrategy,
    OpenPosition,
    exit_actions,
    is_eligible,
    momentum_entry_ok,
)


class NewPoolMomentum:
    """Enter eligible pools with buy pressure and a moderate 5-minute price rise."""

    name = "new_pool_momentum"
    version = "1"

    def __init__(self, settings: MemecoinSettings):
        self._settings = settings

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        if positions:
            return list(exit_actions(positions, snapshot, self._settings))
        if not is_eligible(snapshot, self._settings):
            return []
        if momentum_entry_ok(snapshot, self._settings):
            return [Enter(usd(self._settings.order_usd), "momentum")]
        return []


class RandomEligible:
    """Null baseline: same eligibility and exits, entry chosen by a deterministic hash draw."""

    name = "random_eligible"
    version = "1"

    def __init__(self, settings: MemecoinSettings):
        self._settings = settings

    def _draw(self, snapshot: PoolSnapshot) -> Decimal:
        key = f"{self._settings.seed}|{snapshot.network}|{snapshot.pool_address}|{snapshot.received_timestamp.isoformat()}"
        digest = hashlib.sha256(key.encode()).hexdigest()
        return Decimal(int(digest[:8], 16)) / Decimal(2**32)

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        if positions:
            return list(exit_actions(positions, snapshot, self._settings))
        if not is_eligible(snapshot, self._settings):
            return []
        if self._draw(snapshot) < usd(self._settings.random_entry_probability):
            return [Enter(usd(self._settings.order_usd), "random")]
        return []


class AgentGated:
    """Shared eligibility and exits; enters only when a judgment provider's verdict passes both thresholds.

    A provider error means no entry: an unanswered pool is never traded on an optimistic default.
    """

    def __init__(self, settings: MemecoinSettings, provider: JudgmentProvider):
        self._settings = settings
        self._provider = provider
        self.name = f"agent_gated_{provider.name}"
        self.version = f"1+{provider.version}"

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        if positions:
            return list(exit_actions(positions, snapshot, self._settings))
        if not is_eligible(snapshot, self._settings):
            return []
        try:
            verdict = self._provider.judge(snapshot)
        except ProviderError:
            return []
        if (
            verdict.enter >= usd(self._settings.min_enter_probability)
            and verdict.rug_risk <= usd(self._settings.max_rug_risk)
        ):
            return [Enter(usd(self._settings.order_usd), "agent_gated")]
        return []


class NoTrade:
    name = "no_trade"
    version = "1"

    def __init__(self, settings: MemecoinSettings):
        self._settings = settings

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        return []


_FACTORIES = {
    NewPoolMomentum.name: NewPoolMomentum,
    RandomEligible.name: RandomEligible,
    NoTrade.name: NoTrade,
    "agent_gated_rules": lambda settings: AgentGated(settings, RulesProvider(settings)),
}
STRATEGY_NAMES = tuple(_FACTORIES)


def build_strategy(name: str, settings: MemecoinSettings) -> MemeStrategy:
    factory = _FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"unknown meme coin strategy: {name!r} (available: {', '.join(STRATEGY_NAMES)})")
    return factory(settings)


V2_STRATEGY_NAMES = (Breakout24h.name, DipReversion.name, RandomEligibleV2.name, NoTradeV2.name)
_V2_FACTORIES = {Breakout24h.name: Breakout24h, DipReversion.name: DipReversion, NoTradeV2.name: NoTradeV2}


def build_strategy_v2(
    name: str, settings: MemecoinSettings, *, universe: UniverseSource, sol_usd: SolUsdSource | None = None,
) -> V2Strategy:
    """Operator v2 strategies only (council 2026-10-11). V1 names are not v2 strategies."""
    if name == RandomEligibleV2.name:
        if settings.v2_null_seed is None:
            raise ValueError("v2_null_seed must be set explicitly (it is fixed in the v2 preregistration)")
        return RandomEligibleV2(seed=settings.v2_null_seed, universe=universe, sol_usd=sol_usd)
    factory = _V2_FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"unknown v2 strategy: {name!r} (available: {', '.join(V2_STRATEGY_NAMES)})")
    return factory(universe=universe, sol_usd=sol_usd)
