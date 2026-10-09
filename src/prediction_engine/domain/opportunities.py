from datetime import datetime

from pydantic import Field

from .common import DomainModel, FiniteDecimal, NonNegativeDecimal


class Opportunity(DomainModel):
    """Detected candidate plus the components a report needs to audit it.

    ``strategy_version`` and ``signal`` are optional so opportunities persisted
    by earlier tasks round-trip unchanged. ``signal`` holds the strategy's own
    signal inputs as decimal/timestamp strings; ``costs`` stays a money-only
    map, so non-money signal inputs need their own JSON-safe field.
    """

    opportunity_id: str = Field(min_length=1)
    market_id: str = Field(min_length=1)
    strategy: str = Field(min_length=1)
    observed_at: datetime
    gross_edge: FiniteDecimal
    net_edge: FiniteDecimal
    size: NonNegativeDecimal
    causal_event_id: str = Field(min_length=1)
    costs: dict[str, NonNegativeDecimal] = Field(default_factory=dict)
    strategy_version: str | None = None
    signal: dict[str, str] = Field(default_factory=dict)
