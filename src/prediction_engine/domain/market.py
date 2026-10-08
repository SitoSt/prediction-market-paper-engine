from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from .common import DomainModel, PositiveDecimal, TickSize
from .fees import FeeSchedule


class Market(DomainModel):
    market_id: str = Field(min_length=1)
    token_ids: list[str] = Field(min_length=2, max_length=2)
    outcomes: list[str] = Field(min_length=2, max_length=2)
    title: str = Field(min_length=1)
    rules: str
    resolution_source: str = Field(min_length=1)
    tick_size: TickSize
    minimum_size: PositiveDecimal
    fee_schedule: FeeSchedule | None = None
    status: Literal["open", "closed", "resolved", "unknown"]
    asset: str | None = None
    opens_at: datetime | None = None
    closes_at: datetime | None = None

    @model_validator(mode="after")
    def validate_binary(self):
        if len(set(self.token_ids)) != 2 or len(set(self.outcomes)) != 2:
            raise ValueError("binary market requires two distinct token ids and outcomes")
        return self
