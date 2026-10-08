from datetime import datetime
from typing import Literal

from pydantic import Field

from .common import DomainModel, NonNegativeDecimal


class StrategyRun(DomainModel):
    run_id: str = Field(min_length=1)
    strategy: str = Field(min_length=1)
    strategy_version: str = Field(min_length=1)
    started_at: datetime
    ended_at: datetime | None = None
    bankroll: NonNegativeDecimal
    status: Literal["running", "completed", "stopped", "failed"]
    metrics: dict[str, object] = Field(default_factory=dict)
    stop_reason: str | None = None
