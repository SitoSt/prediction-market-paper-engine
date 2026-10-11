"""Operator v2 strategies (council 2026-10-11, approved by the user): 24 h breakout, dip reversion, 3b null.

Entries only: engine v2 ignores `Enter.usd` and any `Exit`, sizes from settings and exits from the trade plan.
Each strategy owns a `SlotGrid`; only the first snapshot of each (mint, 5-minute slot) can decide, so a signal
does not depend on how often the feed polls a pool (30 s with an open position, 300 s otherwise).
Eligibility is membership of the universe photo in force at the decision instant (injected); the V1
`is_eligible` (pool age 300-3600 s) is NOT used. Signals fire only on the crossing (false/unknown -> true); a
signal the engine drops is lost, never retried. Every fired signal leaves a `SignalRecord` for plan C to persist.
Thresholds are single values fixed a priori, never swept: changing one means a new `version` and a new cut.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from .models import ZERO, PoolSnapshot
from .slots import LAG_SLOTS, Coverage, SlotGrid, SlotObs
from .strategy import Action, Enter, OpenPosition

REVERSION_PRICE_FACTOR = Decimal("0.9")  # R_s <= -10 % over LAG_SLOTS (12 slots, 60 min) <=> P <= 0.9 * Q, exact
REVERSION_LIQUIDITY_FLOOR = Decimal("0.5")   # liquidity_s >= 0.5 * liquidity_{s-12}; below is a liquidity pull
BREAKOUT_FACTOR = Decimal("1.02")        # P_s >= 1.02 * M_s; the 2 % comes from costs, not from data
NULL_ODDS = 2016                         # u < 1/2016: about one draw per mint per week (2016 slots)
NULL_TAG = "random_eligible-v2"
TWO_64 = 2**64

UniverseSource = Callable[[datetime], AbstractSet[str]]
SolUsdSource = Callable[[PoolSnapshot], Decimal]


@dataclass(frozen=True)
class SignalRecord:
    """One fired signal with the council section 5 fields. Plan C persists it (migration v9) and joins the
    engine outcome on (pool_address, decided_at); nothing here touches storage."""

    signal_id: str
    strategy: str
    strategy_version: str
    reason: str
    mint: str
    pool_address: str
    pool_changed: bool
    slot: int
    decided_at: datetime
    price_usd: Decimal
    price_sol: Decimal | None
    max_24h_usd: Decimal | None
    return_12: Decimal | None
    liquidity_usd: Decimal
    liquidity_12_ago_usd: Decimal | None
    h1_change_pct: Decimal | None
    h24_change_pct: Decimal | None
    observed_slots: int
    max_gap_slots: int
    anchored: bool
    warm: bool
    universe_size: int
    seed: int | None = None
    draw: int | None = None


@dataclass(frozen=True)
class Facts:
    """What a condition saw at slot s. A condition returns None when it is false or unknown."""

    obs: SlotObs
    coverage: Coverage
    draw: int | None = None


def breakout_facts(grid: SlotGrid, mint: str, slot: int) -> Facts | None:
    obs = grid.get(mint, slot)
    if obs is None:
        return None
    coverage = grid.coverage(mint, slot)
    if not coverage.warm:
        return None
    high = grid.max_price(mint, slot)
    if high is None or obs.price_usd < BREAKOUT_FACTOR * high:
        return None
    return Facts(obs, coverage)


def reversion_facts(grid: SlotGrid, mint: str, slot: int) -> Facts | None:
    obs = grid.get(mint, slot)
    if obs is None:
        return None
    coverage = grid.coverage(mint, slot)
    if not coverage.warm:
        return None
    lag = grid.get(mint, slot - LAG_SLOTS)
    if lag is None:
        return None
    if obs.price_usd > REVERSION_PRICE_FACTOR * lag.price_usd:
        return None
    if obs.liquidity_usd < REVERSION_LIQUIDITY_FLOOR * lag.liquidity_usd:
        return None
    return Facts(obs, coverage)


def null_draw(seed: int, mint: str, slot: int) -> int:
    """u * 2^64: the first 8 BYTES of sha256(f"{seed}|random_eligible-v2|{mint}|{slot}"), big-endian."""
    digest = hashlib.sha256(f"{seed}|{NULL_TAG}|{mint}|{slot}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def null_selected(draw: int) -> bool:
    return draw * NULL_ODDS < TWO_64             # exact integer form of u < 1/2016


class SlotStrategy:
    """Shared plumbing: grid, universe gate, crossing and signal records. Subclasses define `_facts`."""

    name = "slot_strategy"
    version = "0"
    crossing = True
    _seed: int | None = None

    def __init__(self, *, universe: UniverseSource, sol_usd: SolUsdSource | None = None):
        self._universe = universe
        self._sol_usd = sol_usd
        self.grid = SlotGrid()
        self.signals: list[SignalRecord] = []

    def _facts(self, mint: str, slot: int) -> Facts | None:
        raise NotImplementedError

    def prime(self, snapshots: Iterable[PoolSnapshot]) -> None:
        """Feed history without deciding (replay preload from `preload_start(T)`, restart). Never fires."""
        for snapshot in snapshots:
            self.grid.observe(snapshot)

    def drain_signals(self) -> list[SignalRecord]:
        drained, self.signals = self.signals, []
        return drained

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        obs = self.grid.observe(snapshot)
        if obs is None:
            return []
        universe = self._universe(snapshot.received_timestamp)
        if obs.mint not in universe:
            return []
        facts = self._facts(obs.mint, obs.slot)
        if facts is None:
            return []
        if self.crossing and self._facts(obs.mint, obs.slot - 1) is not None:
            return []
        self.signals.append(self._record(snapshot, facts, len(universe)))
        return [Enter(ZERO, self.name)]                  # engine v2 ignores the amount

    def _rate(self, snapshot: PoolSnapshot) -> Decimal:
        """SOL/USD for the diagnostic `price_sol` only; a source that raises (no price yet) means no field."""
        if self._sol_usd is None:
            return ZERO
        try:
            return self._sol_usd(snapshot)
        except Exception:  # noqa: BLE001 - diagnostics must never break the decision path
            return ZERO

    def _record(self, snapshot: PoolSnapshot, facts: Facts, universe_size: int) -> SignalRecord:
        """Every record carries P, M, R and both liquidities when observable, whichever condition fired."""
        obs, coverage = facts.obs, facts.coverage
        previous = self.grid.previous(obs.mint, obs.slot)
        lag = self.grid.get(obs.mint, obs.slot - LAG_SLOTS)
        rate = self._rate(snapshot)
        return SignalRecord(
            signal_id=f"{self.name}|{obs.mint}|{obs.slot}", strategy=self.name, strategy_version=self.version,
            reason=self.name, mint=obs.mint, pool_address=obs.pool_address,
            pool_changed=previous is not None and previous.pool_address != obs.pool_address,
            slot=obs.slot, decided_at=obs.received_timestamp, price_usd=obs.price_usd,
            price_sol=obs.price_usd / rate if rate > 0 else None,
            max_24h_usd=self.grid.max_price(obs.mint, obs.slot),
            return_12=obs.price_usd / lag.price_usd - 1 if lag is not None else None,
            liquidity_usd=obs.liquidity_usd,
            liquidity_12_ago_usd=lag.liquidity_usd if lag is not None else None,
            h1_change_pct=obs.h1_change_pct, h24_change_pct=obs.h24_change_pct,
            observed_slots=coverage.observed, max_gap_slots=coverage.max_gap, anchored=coverage.anchored,
            warm=coverage.warm, universe_size=universe_size, seed=self._seed, draw=facts.draw,
        )


class Breakout24h(SlotStrategy):
    """Enter when the slot price is at least 2 % above the mint's own 24 h high (council section 1)."""

    name = "breakout_24h"
    version = "1"

    def _facts(self, mint: str, slot: int) -> Facts | None:
        return breakout_facts(self.grid, mint, slot)


class DipReversion(SlotStrategy):
    """Enter after a 10 % drop over 12 slots that kept at least half of its liquidity (council section 2)."""

    name = "dip_reversion"
    version = "1"

    def _facts(self, mint: str, slot: int) -> Facts | None:
        return reversion_facts(self.grid, mint, slot)


class RandomEligibleV2(SlotStrategy):
    """3b null with a portfolio (0.2 SOL only; it does not decide the go/no-go): a fixed draw per (mint, slot)
    among warm universe mints, independent of the polling cadence. No crossing: each slot is its own draw."""

    name = "random_eligible_v2"
    version = "1"
    crossing = False

    def __init__(self, *, seed: int, universe: UniverseSource, sol_usd: SolUsdSource | None = None):
        super().__init__(universe=universe, sol_usd=sol_usd)
        self._seed = seed

    def _facts(self, mint: str, slot: int) -> Facts | None:
        obs = self.grid.get(mint, slot)
        if obs is None:
            return None
        coverage = self.grid.coverage(mint, slot)
        if not coverage.warm:
            return None
        draw = null_draw(self._seed, mint, slot)
        return Facts(obs, coverage, draw=draw) if null_selected(draw) else None


class NoTradeV2:
    """Never enters. Its portfolio must stay at exactly `capital_sol`; any change is an accounting fault."""

    name = "no_trade"
    version = "2"

    def __init__(self, *, universe: UniverseSource | None = None, sol_usd: SolUsdSource | None = None):
        pass

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        return []

    def prime(self, snapshots: Iterable[PoolSnapshot]) -> None:
        pass

    def drain_signals(self) -> list[SignalRecord]:
        return []


class V2Strategy(Protocol):
    name: str
    version: str

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]: ...

    def prime(self, snapshots: Iterable[PoolSnapshot]) -> None: ...

    def drain_signals(self) -> list[SignalRecord]: ...
