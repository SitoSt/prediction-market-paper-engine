from datetime import datetime

from pydantic import Field

from .common import DomainModel, NonNegativeDecimal, PositiveDecimal


class Fill(DomainModel):
    fill_id: str = Field(min_length=1)
    intent_id: str = Field(min_length=1)
    market_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    quantity: PositiveDecimal
    price: PositiveDecimal
    fee: NonNegativeDecimal
    filled_at: datetime
    latency_ms: NonNegativeDecimal = 0
    status: str = "filled"
