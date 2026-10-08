from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from .common import DomainModel, PositiveDecimal, ProbabilityPrice


class OrderIntent(DomainModel):
    intent_id: str = Field(min_length=1)
    market_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    outcome: str = Field(min_length=1)
    side: Literal["buy", "sell"]
    quantity: PositiveDecimal
    limit_price: ProbabilityPrice
    decision_at: datetime
    expires_at: datetime
    risk_constraints: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def expiry_after_decision(self):
        if self.expires_at < self.decision_at:
            raise ValueError("expires_at cannot precede decision_at")
        return self
