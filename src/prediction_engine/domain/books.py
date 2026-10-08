from decimal import Decimal
from enum import Enum
from typing import Literal

from pydantic import Field, field_validator

from .common import DomainModel, NonNegativeDecimal, PositiveDecimal, ProbabilityPrice


class ApplyResult(str, Enum):
    APPLIED = "applied"
    DUPLICATE = "duplicate"
    RESYNC_REQUIRED = "resync_required"


class BookSnapshot(DomainModel):
    token_id: str = Field(min_length=1)
    sequence: int = Field(ge=0)
    bids: dict[ProbabilityPrice, PositiveDecimal] = Field(default_factory=dict)
    asks: dict[ProbabilityPrice, PositiveDecimal] = Field(default_factory=dict)

    @field_validator("bids", mode="after")
    @classmethod
    def order_bids(cls, levels):
        return dict(sorted(levels.items(), reverse=True))

    @field_validator("asks", mode="after")
    @classmethod
    def order_asks(cls, levels):
        return dict(sorted(levels.items()))


class BookDelta(DomainModel):
    token_id: str = Field(min_length=1)
    sequence: int = Field(ge=0)
    side: Literal["bid", "ask"]
    price: ProbabilityPrice
    size: NonNegativeDecimal


class BookState:
    def __init__(self):
        self.token_id: str | None = None
        self.sequence: int | None = None
        self.bids: dict[Decimal, Decimal] = {}
        self.asks: dict[Decimal, Decimal] = {}

    def apply_snapshot(self, snapshot: BookSnapshot) -> None:
        self.token_id = snapshot.token_id
        self.sequence = snapshot.sequence
        self.bids = dict(snapshot.bids)
        self.asks = dict(snapshot.asks)

    def apply_delta(self, delta: BookDelta) -> ApplyResult:
        if self.token_id != delta.token_id or self.sequence is None:
            return ApplyResult.RESYNC_REQUIRED
        if delta.sequence <= self.sequence:
            return ApplyResult.DUPLICATE
        if delta.sequence != self.sequence + 1:
            return ApplyResult.RESYNC_REQUIRED
        book_side = self.bids if delta.side == "bid" else self.asks
        if delta.size == 0:
            book_side.pop(delta.price, None)
        else:
            book_side[delta.price] = delta.size
        self.sequence = delta.sequence
        return ApplyResult.APPLIED
