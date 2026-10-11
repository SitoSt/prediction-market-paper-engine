"""Verdict of a second data source about a pool the primary feed stopped seeing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class SecondaryStatus(StrEnum):
    ALIVE = "alive"
    DEAD = "dead"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class SecondaryResult:
    status: SecondaryStatus
    liquidity_usd: float | None = None
    price_usd: Decimal | None = None
