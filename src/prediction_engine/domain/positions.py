from datetime import datetime
from decimal import Decimal

from pydantic import Field

from .common import DomainModel, FiniteDecimal, NonNegativeDecimal, ProbabilityPrice


class Position(DomainModel):
    position_id: str = Field(min_length=1)
    market_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    outcome: str = Field(min_length=1)
    quantity: NonNegativeDecimal
    cost_basis: NonNegativeDecimal
    updated_at: datetime
    realized_pnl: FiniteDecimal | None = None
    exposed: bool = False
    potential_loss: NonNegativeDecimal = Decimal(0)
    mark_price: ProbabilityPrice | None = None
    marked_at: datetime | None = None

    @property
    def unrealized_pnl(self) -> Decimal | None:
        if self.mark_price is None:
            return None
        return (self.mark_price - self.cost_basis) * self.quantity
