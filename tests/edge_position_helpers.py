"""Builders shared by the offline position evaluator tests (plan D): a fake series and a parameter factory."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from memecoin_helpers import NOW
from slot_helpers import BASE

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.edge.series import ObsRow
from prediction_engine.memecoin.edge.types import EvalParams, UnseenPolicy
from prediction_engine.memecoin.models import usd
from prediction_engine.memecoin.simulator import SimConfig

RATE = Decimal(100)


def row(k, price="1.00", liquidity="100000", rate="100", *, pool="pool-1", mint="MintA", offset=0, snapshot_id=None):
    """The series row of slot BASE + k, received `k * 300 + offset` seconds after NOW."""
    return ObsRow(
        pool_address=pool, mint=mint, slot=BASE + k, snapshot_id=snapshot_id if snapshot_id is not None else k + 1,
        received_at=NOW + timedelta(seconds=k * 300 + offset), price_usd=Decimal(price),
        liquidity_usd=Decimal(liquidity), sol_usd=Decimal(rate),
    )


class FakeSeries:
    """Minimal stand-in for `SeriesStore`: the four read methods, first row of each (pool, slot) wins."""

    def __init__(self, rows):
        self._rows = {}
        for r in rows:
            self._rows.setdefault((r.pool_address, r.slot), r)

    def get(self, pool_address, slot):
        return self._rows.get((pool_address, slot))

    def rows_after(self, pool_address, slot, *, until_slot=None):
        found = [r for (pool, s), r in self._rows.items() if pool == pool_address and s > slot]
        if until_slot is not None:
            found = [r for r in found if r.slot <= until_slot]
        return iter(sorted(found, key=lambda r: r.slot))

    def first_at_or_after(self, pool_address, at):
        found = [r for (pool, _s), r in self._rows.items() if pool == pool_address and r.received_at >= at]
        return min(found, key=lambda r: r.slot, default=None)

    def pools(self):
        return frozenset(pool for pool, _s in self._rows)


def settings(**overrides):
    """Settings with every cost at zero (like the engine tests) unless an override asks for it."""
    fields = {
        "dex_fee_rate": 0, "latency_seconds": 5, "operator_rug_rate": 0, "max_slippage": 0.5,
        "network_fee_sol": 0, "account_deposit_sol": 0,
    }
    fields.update(overrides)
    return MemecoinSettings(**fields)


def make_params(*, rug_mode="entry", unseen=None, end_at=None, **overrides):
    config = settings(**overrides)
    sim = replace(SimConfig.from_settings(config), rug_rate=usd(config.operator_rug_rate))
    return EvalParams(
        settings=config, sim=sim, rug_mode=rug_mode, unseen=unseen or UnseenPolicy(),
        end_at=end_at or NOW + timedelta(days=30),
    )
