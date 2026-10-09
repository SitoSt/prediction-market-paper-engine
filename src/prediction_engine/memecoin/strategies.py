"""Reference strategies. Experimental baselines, not recommendations: `random_eligible` is the null."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .models import PoolSnapshot, usd
from .strategy import (
    Action,
    Enter,
    MemeStrategy,
    OpenPosition,
    exit_actions,
    is_eligible,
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
        window = snapshot.windows["m5"]
        ratio = Decimal(window.buys) / Decimal(max(window.sells, 1))
        low = usd(self._settings.min_price_change_m5_pct)
        high = usd(self._settings.max_price_change_m5_pct)
        if ratio >= usd(self._settings.min_buy_sell_ratio) and low <= window.price_change_pct <= high:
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
}
STRATEGY_NAMES = tuple(_FACTORIES)


def build_strategy(name: str, settings: MemecoinSettings) -> MemeStrategy:
    factory = _FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"unknown meme coin strategy: {name!r} (available: {', '.join(STRATEGY_NAMES)})")
    return factory(settings)
