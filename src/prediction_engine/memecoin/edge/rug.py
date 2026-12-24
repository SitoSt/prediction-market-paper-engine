"""Per-entry rug draw with nested thresholds (council 2026-10-12, section 2; resolution R4).

One 64-bit draw per entry; the same draw serves every rate, so `rugged(d, 0.005)` implies `rugged(d, 0.02)` implies
`rugged(d, 0.05)`. `slot` is the slot of the REAL entry row, not of the signal. Pure: no clock, no I/O.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal, localcontext

RUG_TAG = "rug-entry-v2"
TWO_64 = 2**64


def entry_draw(seed: int, arm: str, strategy: str, mint: str, slot: int) -> int:
    """First 8 bytes (big-endian) of sha256(f"{seed}|rug-entry-v2|{strategy}|{arm}|{mint}|{slot}")."""
    digest = hashlib.sha256(f"{seed}|{RUG_TAG}|{strategy}|{arm}|{mint}|{slot}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def rugged(draw: int, rate: Decimal) -> bool:
    """Exact comparison `draw < rate * 2**64` (precision 50, so a 64-bit draw is never rounded)."""
    with localcontext() as ctx:
        ctx.prec = 50
        return Decimal(draw) < rate * TWO_64
