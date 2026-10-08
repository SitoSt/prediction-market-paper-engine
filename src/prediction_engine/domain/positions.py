from datetime import datetime

from pydantic import Field

from .common import DomainModel, FiniteDecimal, NonNegativeDecimal


class Position(DomainModel):
    position_id: str = Field(min_length=1)
    market_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    outcome: str = Field(min_length=1)
    quantity: NonNegativeDecimal
    cost_basis: NonNegativeDecimal
    updated_at: datetime
    realized_pnl: FiniteDecimal | None = None
