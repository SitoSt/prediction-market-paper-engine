"""After-the-fact labels for evaluating decisions. Never available to a decision at its own time."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from .models import PoolSnapshot


@dataclass(frozen=True)
class Label:
    snapshot_id: int
    horizon_seconds: int
    forward_return_pct: Decimal | None
    rug: bool


def label_pool(
    items: Sequence[tuple[int, PoolSnapshot]], horizon_seconds: int, rug_drop: Decimal = Decimal("0.7"),
) -> list[Label]:
    """Label every snapshot of ONE pool (receipt order) by what the following snapshots show."""
    labels: list[Label] = []
    floor_ratio = Decimal(1) - rug_drop
    for index, (snapshot_id, snapshot) in enumerate(items):
        target = snapshot.received_timestamp.timestamp() + horizon_seconds
        forward: Decimal | None = None
        rug = False
        for later_id, later in items[index + 1:]:
            if snapshot.liquidity_usd > 0 and later.liquidity_usd <= snapshot.liquidity_usd * floor_ratio:
                rug = True
            if later.received_timestamp.timestamp() >= target:
                forward = (later.price_usd / snapshot.price_usd - 1) * 100
                break
        labels.append(Label(snapshot_id, horizon_seconds, forward, rug))
    return labels
