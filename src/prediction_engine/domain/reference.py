from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from .common import DomainModel, PositiveDecimal

ReferenceValueKind = Literal["spot", "twap"]


class ReferencePrice(DomainModel):
    """Normalized spot or TWAP reference price for one supported asset."""

    symbol: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    source: str = Field(min_length=1)
    value_kind: ReferenceValueKind
    price: PositiveDecimal
    provider_timestamp: datetime
    received_timestamp: datetime
    is_snapshot: bool = False


class ReferenceFeedDiagnostic(DomainModel):
    """Retained feed-level observation: rejections, provider errors, connection states."""

    event_type: str = Field(min_length=1)
    detail: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    observed_at: datetime


class ReferenceFeedAvailability(DomainModel):
    """Whether the reference feed can currently serve prices, and why not when it cannot."""

    available: bool
    reason: str | None = None
    since: datetime
