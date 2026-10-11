"""Five-minute slot grid per mint for the operator v2 strategies (council 2026-10-11, section 0).

Only the FIRST emitted snapshot of each (mint, slot) counts; later ones in the same slot, late rows and rows
without a mint are ignored. Every answer is a pure function of the last `RETAIN_SLOTS` slots of one mint, so a
replay from T (or a restart at T) that primes a fresh grid with the snapshots received from `preload_start(T)`
gives the same answers as a process that never stopped.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from .models import PoolSnapshot

SLOT_SECONDS = 300                            # fixed by the council; NOT `coverage_slot_seconds` (configurable)
SLOT = timedelta(seconds=SLOT_SECONDS)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
WINDOW_SLOTS = 288                            # 24 h: the high M_s and the observed count read [s-288, s-1]
MIN_OBSERVED_SLOTS = 260                      # of 288
MAX_GAP_SLOTS = 12                            # 60 min
ANCHOR_SLOTS = 12                             # age: some observed slot in [s-300, s-288] (bounded "first slot")
HORIZON_SLOTS = WINDOW_SLOTS + ANCHOR_SLOTS   # the condition at s reads [s-300, s]
RETAIN_SLOTS = HORIZON_SLOTS + 2              # the crossing also reads the condition at s-1: keep [s-301, s]
LAG_SLOTS = 12                                # R_s and the liquidity guard compare with slot s-12 (60 min)


def slot_of(timestamp: datetime) -> int:
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("slot_of needs a timezone-aware timestamp")
    return (timestamp - EPOCH) // SLOT


def slot_start(slot: int) -> datetime:
    return EPOCH + slot * SLOT


def preload_start(at: datetime) -> datetime:
    """First instant a replay from `at` (or a restart at `at`) must prime; aligned to a slot boundary."""
    return slot_start(slot_of(at) - RETAIN_SLOTS)


@dataclass(frozen=True)
class SlotObs:
    mint: str
    slot: int
    received_timestamp: datetime
    pool_address: str
    price_usd: Decimal
    liquidity_usd: Decimal
    h1_change_pct: Decimal | None
    h24_change_pct: Decimal | None


def _change(snapshot: PoolSnapshot, key: str) -> Decimal | None:
    window = snapshot.windows.get(key)
    return window.price_change_pct if window is not None else None


class SlotGrid:
    def __init__(self) -> None:
        self._series: dict[str, dict[int, SlotObs]] = {}
        self._last: dict[str, int] = {}

    def observe(self, snapshot: PoolSnapshot) -> SlotObs | None:
        """Record `snapshot` if it is the first of its (mint, slot). None: no mint, same slot again, or late."""
        mint = snapshot.token_address
        if mint is None:
            return None
        slot = slot_of(snapshot.received_timestamp)
        last = self._last.get(mint)
        if last is not None and slot <= last:
            return None
        obs = SlotObs(
            mint=mint, slot=slot, received_timestamp=snapshot.received_timestamp,
            pool_address=snapshot.pool_address, price_usd=snapshot.price_usd, liquidity_usd=snapshot.liquidity_usd,
            h1_change_pct=_change(snapshot, "h1"), h24_change_pct=_change(snapshot, "h24"),
        )
        series = self._series.setdefault(mint, {})
        series[slot] = obs
        self._last[mint] = slot
        for old in [k for k in series if k <= slot - RETAIN_SLOTS]:
            del series[old]
        return obs

    def get(self, mint: str, slot: int) -> SlotObs | None:
        return self._series.get(mint, {}).get(slot)

    def previous(self, mint: str, slot: int) -> SlotObs | None:
        """Latest observed slot before `slot` inside the horizon [slot-300, slot-1]."""
        series = self._series.get(mint, {})
        earlier = [k for k in series if slot - HORIZON_SLOTS <= k < slot]
        return series[max(earlier)] if earlier else None


def build_grid(snapshots: Iterable[PoolSnapshot]) -> SlotGrid:
    grid = SlotGrid()
    for snapshot in snapshots:
        grid.observe(snapshot)
    return grid
