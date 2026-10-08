from datetime import datetime
from typing import Any

from pydantic import Field

from .common import DomainModel


class MarketEvent(DomainModel):
    event_type: str = Field(min_length=1)
    raw_payload: dict[str, Any]
    provider_timestamp: datetime
    received_timestamp: datetime
    source: str = Field(min_length=1)
    schema_version: str = Field(min_length=1)
    sequence: int | None = Field(default=None, ge=0)
    event_id: str | None = None
