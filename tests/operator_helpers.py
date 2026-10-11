"""Builders for operator tests: a no-warm-up slot strategy, rates, settings."""

from datetime import timedelta
from decimal import Decimal

from memecoin_helpers import NOW, make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.slots import SlotGrid
from prediction_engine.memecoin.strategies_v2 import Facts, NoTradeV2, SlotStrategy
from prediction_engine.memecoin.watch import WSOL, SolUsdTracker

REF = MemecoinSettings().reference_sol_pool
CHEAP_LINE = Decimal("0.95")


def cheap_facts(grid: SlotGrid, mint: str, slot: int) -> Facts | None:
    obs = grid.get(mint, slot)
    if obs is None or obs.price_usd > CHEAP_LINE:
        return None
    return Facts(obs, grid.coverage(mint, slot))


class Cheap(SlotStrategy):
    """Test strategy on the real slot plumbing (universe gate, crossing, signal records) without the 24 h warm-up:
    fires when the slot price crosses down to 0.95 or less."""

    name = "cheap"
    version = "test"

    def _facts(self, mint, slot):
        return cheap_facts(self.grid, mint, slot)


def make_strategies(universe, sol_usd):
    return {"cheap": Cheap(universe=universe, sol_usd=sol_usd), "no_trade": NoTradeV2()}


def op_settings(**overrides):
    fields = {"v2_null_seed": 1, "reentry_cooldown_seconds": 0, "operator_rug_rate": 0, "latency_seconds": 5,
              "unverified_close_seconds": 3600, "verification_window_seconds": 600}
    fields.update(overrides)
    return MemecoinSettings(**fields)


def tracker(*seconds, price="150"):
    """A SOL/USD tracker with a reference observed at each of these offsets from NOW."""
    rates = SolUsdTracker(timedelta(seconds=900))
    for offset in seconds:
        rates.update(make_snapshot(pool=REF, at=offset, price=price, token=WSOL))
    return rates


def at(seconds):
    return NOW + timedelta(seconds=seconds)
