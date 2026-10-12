"""Shadow choice (the matched null of a signal): coins that could have been picked at random in that slot.

Contract:
- candidates = the universe in force at the signal's decision instant, minus the signal's coin, that have a row in the
  signal's slot and a warm 24 h window there (`grid.coverage(m, slot).warm`), read through the public grid API;
- they are ordered by `shadow_sort_key` (a sha256 hex of the seed, strategy, signal coin, slot and candidate; the
  candidate's mint breaks ties) and the first K are taken. Fewer than `min_candidates` candidates: `thin_universe`,
  no shadows. The order never depends on how the universe set was built or on arrival order;
- the caller must call this BEFORE any candidate observes slot s+2 (the grid then forgets the anchor s-300).
"""

from __future__ import annotations

import hashlib
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Literal

from ..slots import SlotGrid
from ..strategies_v2 import SignalRecord

SHADOW_TAG = "shadow-v2"
Status = Literal["ok", "thin_universe"]


@dataclass(frozen=True)
class ShadowPick:
    mint: str
    pool_address: str
    rank: int                                      # position 0..K-1 in the hash order
    sort_key: str


def shadow_sort_key(seed: int, strategy: str, signal_mint: str, slot: int, candidate_mint: str) -> str:
    text = f"{seed}|{SHADOW_TAG}|{strategy}|{signal_mint}|{slot}|{candidate_mint}"
    return hashlib.sha256(text.encode()).hexdigest()


def pick_shadows(seed: int, record: SignalRecord, universe: AbstractSet[str], grid: SlotGrid, *, k: int = 20,
                 min_candidates: int = 10) -> tuple[Status, tuple[ShadowPick, ...], int]:
    """(status, picks, number of candidates). `universe` is `universe(record.decided_at)`."""
    candidates: list[tuple[str, str, str]] = []
    for mint in universe:
        if mint == record.mint:
            continue
        observed = grid.get(mint, record.slot)
        if observed is None or not grid.coverage(mint, record.slot).warm:
            continue
        candidates.append((shadow_sort_key(seed, record.strategy, record.mint, record.slot, mint), mint,
                           observed.pool_address))
    candidates.sort()
    if len(candidates) < min_candidates:
        return "thin_universe", (), len(candidates)
    picks = tuple(ShadowPick(mint, pool, rank, key) for rank, (key, mint, pool) in enumerate(candidates[:k]))
    return "ok", picks, len(candidates)
