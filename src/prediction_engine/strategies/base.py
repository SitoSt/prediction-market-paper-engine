"""Deterministic strategy protocol, evaluation context, and run identity.

Strategies are pure decision functions over normalized domain inputs: they
receive the triggering event plus a caller-built context and return bounded
paper order intents. They never call the clock, never emit live orders, and
an LLM never participates in producing an executable intent. All money
arithmetic in implementations runs under an explicit high-precision
``decimal`` context, never the caller's ambient context.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field, model_validator

from prediction_engine.domain import (
    Market,
    MarketEvent,
    OrderIntent,
    ReferencePrice,
    StrategyRun,
)
from prediction_engine.domain.common import DomainModel
from prediction_engine.risk import BookObservation


class StrategyContext(DomainModel):
    """Immutable evaluation inputs handed to a strategy with each event.

    ``books`` must cover exactly the market's two tokens with observations
    whose ``token_id`` and ``market_id`` agree with their key and market;
    freshness and synchronization gates are enforced by the consuming
    strategy, not by this container.

    ``reference`` is optional so existing call sites remain valid (and
    momentum can read normalized reference-price history without using
    future data).
    """

    run_id: str = Field(min_length=1)
    now: datetime
    market: Market
    books: dict[str, BookObservation]
    reference: list[ReferencePrice] | None = None

    @model_validator(mode="after")
    def books_cover_market_tokens(self):
        if set(self.books) != set(self.market.token_ids):
            raise ValueError("context books must cover exactly the market's two token ids")
        for token_id, observation in self.books.items():
            if observation.token_id != token_id:
                raise ValueError(f"book observation for {token_id} reports token {observation.token_id}")
            if observation.market_id != self.market.market_id:
                raise ValueError(f"book observation for {token_id} belongs to another market")
        return self


@runtime_checkable
class Strategy(Protocol):
    """Deterministic event-to-intents mapping with versioned configuration."""

    name: str
    version: str

    @property
    def config_identity(self) -> str: ...

    def on_event(self, event: MarketEvent, context: StrategyContext) -> Sequence[OrderIntent]: ...


def config_fingerprint(settings: BaseModel) -> str:
    """Stable SHA-256 fingerprint of a settings model's serialized values."""
    payload = json.dumps(settings.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def new_strategy_run(
    strategy: Strategy, *, run_id: str, started_at: datetime, bankroll: Decimal,
) -> StrategyRun:
    """Open a ``StrategyRun`` stamped with the strategy's version/config identity."""
    return StrategyRun(
        run_id=run_id, strategy=strategy.name, strategy_version=strategy.version,
        started_at=started_at, bankroll=bankroll, status="running",
        metrics={"config_identity": strategy.config_identity},
    )
