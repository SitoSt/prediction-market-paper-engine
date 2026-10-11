"""Judgment providers for the agent loop. A provider turns one snapshot into a verdict.

`RulesProvider` is the free, deterministic baseline; LLM providers implement the same protocol later.
A provider that cannot answer raises `ProviderError`; callers must then NOT trade the pool.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from prediction_engine.config import MemecoinSettings

from .models import PoolSnapshot
from .strategy import momentum_entry_ok

ZERO = Decimal(0)
ONE = Decimal(1)


class ProviderError(Exception):
    """The provider could not produce a verdict for this snapshot (timeout, budget, bad output)."""


@dataclass(frozen=True)
class Verdict:
    rug_risk: Decimal          # estimated probability the pool is a rug, 0..1
    enter: Decimal             # probability the entry is worth taking, 0..1


class JudgmentProvider(Protocol):
    name: str
    version: str

    def judge(self, snapshot: PoolSnapshot) -> Verdict: ...


class RulesProvider:
    """Additive rug-risk heuristic plus the momentum entry signal. Weights are placeholders, not fitted."""

    name = "rules"
    version = "1"

    def __init__(self, settings: MemecoinSettings):
        self._settings = settings

    def judge(self, snapshot: PoolSnapshot) -> Verdict:
        risk = Decimal("0.05")
        if snapshot.liquidity_usd < 10_000:
            risk += Decimal("0.25")
        elif snapshot.liquidity_usd < 20_000:
            risk += Decimal("0.10")
        if snapshot.age_seconds < 600:
            risk += Decimal("0.15")
        window = snapshot.windows["m5"]
        if window.sells > window.buys:
            risk += Decimal("0.20")
        if snapshot.fdv_usd is None:
            risk += Decimal("0.10")
        elif snapshot.liquidity_usd == 0 or snapshot.fdv_usd / snapshot.liquidity_usd > 50:
            risk += Decimal("0.25")
        if window.price_change_pct > 100:
            risk += Decimal("0.15")
        enter = ONE if momentum_entry_ok(snapshot, self._settings) else ZERO
        return Verdict(rug_risk=min(risk, ONE), enter=enter)
