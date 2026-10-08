from datetime import datetime

from pydantic import Field

from .common import DomainModel, FiniteDecimal, NonNegativeDecimal


class Opportunity(DomainModel):
    opportunity_id: str = Field(min_length=1)
    market_id: str = Field(min_length=1)
    strategy: str = Field(min_length=1)
    observed_at: datetime
    gross_edge: FiniteDecimal
    net_edge: FiniteDecimal
    size: NonNegativeDecimal
    causal_event_id: str = Field(min_length=1)
    costs: dict[str, NonNegativeDecimal] = Field(default_factory=dict)
