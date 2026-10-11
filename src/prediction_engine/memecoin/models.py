"""Validated meme coin models. Money is USD `Decimal`; timestamps are timezone-aware UTC."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field

from prediction_engine.domain.common import (
    DomainModel,
    FiniteDecimal,
    NonNegativeDecimal,
    PositiveDecimal,
)

ZERO = Decimal(0)


def usd(value: float | str) -> Decimal:
    """Config floats become fixed Decimals; no binary float noise enters money arithmetic."""
    return Decimal(str(value))


class PoolWindow(DomainModel):
    buys: int = Field(ge=0)
    sells: int = Field(ge=0)
    volume_usd: NonNegativeDecimal
    price_change_pct: FiniteDecimal


class PoolSnapshot(DomainModel):
    """One observation of a pool, containing only what was known at `received_timestamp`."""

    network: str = Field(min_length=1)
    pool_address: str = Field(min_length=1)
    token_address: str | None = None
    name: str
    pool_created_at: datetime
    price_usd: PositiveDecimal
    liquidity_usd: NonNegativeDecimal
    fdv_usd: NonNegativeDecimal | None = None
    windows: dict[str, PoolWindow]
    source: str = Field(min_length=1)
    received_timestamp: datetime

    @property
    def age_seconds(self) -> float:
        return (self.received_timestamp - self.pool_created_at).total_seconds()


class MemeTrade(DomainModel):
    """One simulated order outcome, or an end-of-run mark of a position still held.

    `usd_amount`: buy = USD spent on the swap (DEX fee included); sell = net USD received;
    mark = net USD the position would fetch if sold at the last snapshot (0 when unsellable).
    """

    trade_id: str = Field(min_length=1)
    position_id: str = Field(min_length=1)
    network: str = Field(min_length=1)
    pool_address: str = Field(min_length=1)
    side: Literal["buy", "sell", "mark"]
    status: Literal["filled", "rejected", "marked"]
    reason: str | None = None
    quantity: NonNegativeDecimal
    usd_amount: NonNegativeDecimal
    price_usd: NonNegativeDecimal | None = None
    fee_usd: NonNegativeDecimal = ZERO
    network_fee_usd: NonNegativeDecimal = ZERO
    impact: NonNegativeDecimal | None = None
    decided_at: datetime
    executed_at: datetime

    @property
    def cash_effect(self) -> Decimal:
        if self.status == "rejected":
            return ZERO
        if self.side == "buy":
            return -(self.usd_amount + self.network_fee_usd)
        return self.usd_amount - self.network_fee_usd
