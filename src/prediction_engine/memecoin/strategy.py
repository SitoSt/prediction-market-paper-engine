"""Strategy contract and the rules every reference strategy shares (eligibility and exits)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from prediction_engine.config import MemecoinSettings

from .models import PoolSnapshot, usd


@dataclass(frozen=True)
class Enter:
    usd: Decimal
    reason: str = "entry"


@dataclass(frozen=True)
class Exit:
    position_id: str
    reason: str


Action = Enter | Exit


@dataclass(frozen=True)
class OpenPosition:
    position_id: str
    network: str
    pool_address: str
    quantity: Decimal
    cost_usd: Decimal
    entry_price_usd: Decimal
    opened_at: datetime
    exit_pending: bool = False


class MemeStrategy(Protocol):
    """Deterministic strategy. It sees one snapshot and the positions held in that snapshot's pool."""

    name: str
    version: str

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]: ...


def is_eligible(snapshot: PoolSnapshot, settings: MemecoinSettings) -> bool:
    return (
        snapshot.liquidity_usd >= usd(settings.min_liquidity_usd)
        and settings.min_age_seconds <= snapshot.age_seconds <= settings.max_age_seconds
    )


def exit_reason(position: OpenPosition, snapshot: PoolSnapshot, settings: MemecoinSettings) -> str | None:
    """Spot-price exit rules shared by every strategy so comparisons isolate the entry rule."""
    change_pct = (snapshot.price_usd / position.entry_price_usd - 1) * 100
    if change_pct >= usd(settings.take_profit_pct):
        return "take_profit"
    if change_pct <= -usd(settings.stop_loss_pct):
        return "stop_loss"
    if (snapshot.received_timestamp - position.opened_at).total_seconds() >= settings.max_hold_seconds:
        return "max_hold"
    return None


def exit_actions(positions: Sequence[OpenPosition], snapshot: PoolSnapshot, settings: MemecoinSettings) -> list[Exit]:
    actions: list[Exit] = []
    for position in positions:
        if position.exit_pending:
            continue
        reason = exit_reason(position, snapshot, settings)
        if reason is not None:
            actions.append(Exit(position.position_id, reason))
    return actions


def momentum_entry_ok(snapshot: PoolSnapshot, settings: MemecoinSettings) -> bool:
    """Buy pressure plus a moderate 5-minute rise: the entry condition shared by momentum and the rules provider."""
    window = snapshot.windows["m5"]
    ratio = Decimal(window.buys) / Decimal(max(window.sells, 1))
    low = usd(settings.min_price_change_m5_pct)
    high = usd(settings.max_price_change_m5_pct)
    return ratio >= usd(settings.min_buy_sell_ratio) and low <= window.price_change_pct <= high
