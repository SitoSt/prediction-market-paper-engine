from pydantic import Field

from .common import DomainModel, NonNegativeDecimal


class FeeSchedule(DomainModel):
    rate: NonNegativeDecimal
    formula: str = Field(min_length=1)
    currency: str = "USD"
    metadata: dict[str, object] = Field(default_factory=dict)
