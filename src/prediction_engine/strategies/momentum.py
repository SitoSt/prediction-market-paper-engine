"""Momentum benchmark strategy (experimental, NOT an arbitrage strategy).

The signal is the **spot** reference-price change over ``window_seconds``:
the latest causal spot price versus the latest spot price at or before
``now - window_seconds``. The change is expressed in basis points and must
cross ``threshold_bps`` (at the limit counts as crossed, matching the risk
and complete-set at-limit convention). An up-cross buys the market's ``Up``
outcome, a down-cross buys ``Down``; a market without an Up/Down outcome
pair produces no signal. TWAP observations are ignored so the window never
mixes value kinds.

No look-ahead: only reference observations with provider and receive
timestamps at or before the caller's ``now`` are read, and the current price
must be at most ``max_price_age_ms`` old (the same cap bounds book data).
Missing, stale, future-dated, or mismatched reference history degrades to
"no signal" without raising.

Delay semantics (stateful, keyed by market): the first evaluation whose
signal crosses records a crossing at that ``now``. Entry only unlocks at an
evaluation whose ``now`` is at or after ``crossing + delay_ms``, while the
signal still qualifies and the target outcome's best ask is at or below
``max_entry_price``. Exactly one intent is emitted per crossing; a signal
that reverts clears the pending crossing and re-arming starts a new delay.

Crossing state is pruned as soon as ANY event (book or non-book) reports the
market as untradable (not open, no Up/Down pair, or no asset), so a market
that resolves or closes does not leak state. The crossing cache is also
capped at ``MOMENTUM_MAX_CROSSING_STATES`` with FIFO eviction, bounding
memory even if many markets stay open concurrently.

This is a benchmark. It is never labelled arbitrage, and its default
configuration is a conservative placeholder, not evidence of edge. Threshold
tuning must use a calibration interval separate from the held-out evaluation
interval; the threshold is part of ``config_identity`` so replay can version
distinct threshold sets (Tasks 11–12).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from prediction_engine.config import StrategySettings
from prediction_engine.domain import (
    BookSnapshot,
    Market,
    MarketEvent,
    Opportunity,
    OrderIntent,
    ReferencePrice,
)
from prediction_engine.risk import BookObservation

from .base import StrategyContext, config_fingerprint

MOMENTUM_STRATEGY_NAME = "momentum"
MOMENTUM_STRATEGY_VERSION = "1.0.0"

MOMENTUM_DECIMAL_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)
BPS = Decimal(10000)
REFERENCE_VALUE_KIND = "spot"
MOMENTUM_MAX_CROSSING_STATES = 1024

Direction = Literal["up", "down"]


class MomentumConfig(BaseModel):
    """Signal parameters of the momentum benchmark (plan-pinned interface)."""

    model_config = ConfigDict(extra="forbid")

    window_seconds: int = Field(gt=0, le=86400)
    threshold_bps: float = Field(gt=0, le=10000)
    delay_ms: int = Field(default=0, ge=0)
    max_price_age_ms: int = Field(default=5000, gt=0)
    max_entry_price: float = Field(default=0.99, gt=0, le=1.0)


@dataclass(frozen=True)
class MomentumSignal:
    """A qualifying reference-price window and the direction it crossed."""

    direction: Direction
    start: ReferencePrice
    end: ReferencePrice
    change_bps: Decimal


@dataclass
class CrossingState:
    """Per-market delay state: when the current crossing was first seen."""

    crossing_at: datetime
    direction: Direction
    entered: bool = False


@dataclass(frozen=True)
class OutcomeMapping:
    """The Up/Down outcomes and their token ids, resolved by outcome name."""

    up_token: str
    up_outcome: str
    down_token: str
    down_outcome: str


class MomentumStrategy:
    """Deterministic benchmark: returns zero or one bounded buy intent."""

    name = MOMENTUM_STRATEGY_NAME
    version = MOMENTUM_STRATEGY_VERSION
    _BOOK_EVENT_TYPES = frozenset({"book_snapshot", "book_delta"})

    def __init__(self, *, settings: StrategySettings):
        self._settings = settings
        self._config = MomentumConfig(
            window_seconds=settings.momentum_window_seconds,
            threshold_bps=settings.momentum_threshold_bps,
            delay_ms=settings.momentum_delay_ms,
            max_price_age_ms=settings.momentum_max_price_age_ms,
            max_entry_price=settings.momentum_max_entry_price,
        )
        self._threshold_bps = Decimal(str(settings.momentum_threshold_bps))
        self._window = timedelta(seconds=settings.momentum_window_seconds)
        self._delay = timedelta(milliseconds=settings.momentum_delay_ms)
        self._max_price_age = timedelta(milliseconds=settings.momentum_max_price_age_ms)
        self._max_entry_price = Decimal(str(settings.momentum_max_entry_price))
        self._intent_ttl = timedelta(seconds=settings.momentum_intent_ttl_seconds)
        self._opportunities: list[Opportunity] = []
        self._crossings: dict[str, CrossingState] = {}

    @property
    def config_identity(self) -> str:
        return config_fingerprint(self._settings)

    def on_event(self, event: MarketEvent, context: StrategyContext) -> Sequence[OrderIntent]:
        if not self._tradable_market(context.market):
            self._crossings.pop(context.market.market_id, None)
            return []
        if not self._settings.momentum_enabled or event.event_type not in self._BOOK_EVENT_TYPES:
            return []
        detection = self._evaluate(event, context)
        if detection is None:
            return []
        opportunity, intent = detection
        self._opportunities.append(opportunity)
        return [intent]

    def _tradable_market(self, market: Market) -> bool:
        return bool(market.asset) and market.status == "open" and _outcome_mapping(market) is not None

    def _remember_crossing(self, market_id: str, state: CrossingState) -> None:
        if market_id not in self._crossings and len(self._crossings) >= MOMENTUM_MAX_CROSSING_STATES:
            self._crossings.pop(next(iter(self._crossings)))
        self._crossings[market_id] = state

    def pop_opportunities(self) -> list[Opportunity]:
        """Drain detected opportunities (for persistence by the orchestrator)."""
        drained, self._opportunities = self._opportunities, []
        return drained

    def _evaluate(
        self, event: MarketEvent, context: StrategyContext,
    ) -> tuple[Opportunity, OrderIntent] | None:
        market = context.market
        now = context.now
        signal = self._signal(market, context.reference, now)
        if signal is None:
            self._crossings.pop(market.market_id, None)
            return None
        state = self._crossings.get(market.market_id)
        if state is None or state.direction != signal.direction:
            state = CrossingState(crossing_at=now, direction=signal.direction)
            self._remember_crossing(market.market_id, state)
        if state.entered or now < state.crossing_at + self._delay:
            return None
        snapshots = self._usable_snapshots(market, context.books, now)
        if snapshots is None:
            return None
        mapping = _outcome_mapping(market)
        target_token = mapping.up_token if signal.direction == "up" else mapping.down_token
        target_outcome = mapping.up_outcome if signal.direction == "up" else mapping.down_outcome
        asks = snapshots[target_token].asks
        if not asks:
            return None
        best_ask = min(asks)
        if best_ask > self._max_entry_price:
            return None
        state.entered = True
        causal_event_id = _causal_event_id(event)
        opportunity = Opportunity(
            opportunity_id=_opportunity_id(market, causal_event_id, signal),
            market_id=market.market_id,
            strategy=self.name,
            observed_at=now,
            gross_edge=Decimal(0),
            net_edge=Decimal(0),
            size=market.minimum_size,
            causal_event_id=causal_event_id,
            strategy_version=self.version,
            signal={
                "reference_kind": signal.end.value_kind,
                "window_seconds": str(self._config.window_seconds),
                "window_start_price": str(signal.start.price),
                "window_end_price": str(signal.end.price),
                "change_bps": str(signal.change_bps),
                "threshold_bps": str(self._threshold_bps),
                "direction": signal.direction,
                "crossing_timestamp": state.crossing_at.isoformat(),
            },
        )
        intent = OrderIntent(
            intent_id=f"{opportunity.opportunity_id}:{target_token}",
            market_id=market.market_id,
            token_id=target_token,
            outcome=target_outcome,
            side="buy",
            quantity=market.minimum_size,
            limit_price=best_ask,
            decision_at=now,
            expires_at=now + self._intent_ttl,
            risk_constraints={
                "net_edge": Decimal(0),
                "requires_reference": True,
                "opportunity_id": opportunity.opportunity_id,
                "strategy": self.name,
                "strategy_version": self.version,
                "config_identity": self.config_identity,
            },
        )
        return opportunity, intent

    def _signal(
        self, market: Market, reference: list[ReferencePrice] | None, now: datetime,
    ) -> MomentumSignal | None:
        if not reference or not market.asset:
            return None
        symbol = market.asset.upper()
        history = [
            price for price in reference
            if price.symbol.upper() == symbol
            and price.value_kind == REFERENCE_VALUE_KIND
            and price.provider_timestamp <= now
            and price.received_timestamp <= now
        ]
        if not history:
            return None
        history.sort(key=lambda price: (price.provider_timestamp, price.received_timestamp))
        end = history[-1]
        window_start = now - self._window
        # Baseline: the last spot observation at or before the window start.
        # Historical snapshots (is_snapshot=True) are valid anchors — they are
        # the same normalized spot prices a live tick would carry, just
        # ingested during the initial warm-up.
        start = None
        for price in history:
            if price.provider_timestamp > window_start:
                break
            start = price
        if start is None:
            return None
        if start.price <= 0:
            # No valid ratio; a zero/negative baseline cannot anchor the window.
            # Returning None clears any pending crossing just like a freshness
            # failure — consistent with the degrade-to-no-signal contract.
            return None
        for timestamp in (end.provider_timestamp, end.received_timestamp):
            if now - timestamp > self._max_price_age:
                return None
        with localcontext(MOMENTUM_DECIMAL_CONTEXT):
            change_bps = ((end.price - start.price) / start.price) * BPS
        direction: Direction
        if change_bps >= self._threshold_bps:
            direction = "up"
        elif change_bps <= -self._threshold_bps:
            direction = "down"
        else:
            return None
        return MomentumSignal(direction=direction, start=start, end=end, change_bps=change_bps)

    def _usable_snapshots(
        self, market: Market, books: dict[str, BookObservation], now: datetime,
    ) -> dict[str, BookSnapshot] | None:
        snapshots: dict[str, BookSnapshot] = {}
        for token_id in market.token_ids:
            observation = books.get(token_id)
            if observation is None:
                return None
            snapshot = self._usable_snapshot(observation, market, token_id, now)
            if snapshot is None:
                return None
            snapshots[token_id] = snapshot
        return snapshots

    def _usable_snapshot(
        self, observation: BookObservation, market: Market, token_id: str, now: datetime,
    ) -> BookSnapshot | None:
        if not observation.connected or not observation.synchronized:
            return None
        if observation.market_id != market.market_id or observation.token_id != token_id:
            return None
        snapshot = observation.snapshot
        if snapshot is None or snapshot.token_id != token_id:
            return None
        for timestamp in (observation.provider_timestamp, observation.received_timestamp):
            if timestamp is None or timestamp > now:
                return None
            if now - timestamp > self._max_price_age:
                return None
        return snapshot


def _outcome_mapping(market: Market) -> OutcomeMapping | None:
    lowered = [outcome.lower() for outcome in market.outcomes]
    if "up" not in lowered or "down" not in lowered:
        return None
    up_index = lowered.index("up")
    down_index = lowered.index("down")
    return OutcomeMapping(
        up_token=market.token_ids[up_index],
        up_outcome=market.outcomes[up_index],
        down_token=market.token_ids[down_index],
        down_outcome=market.outcomes[down_index],
    )


def _opportunity_id(market: Market, causal_event_id: str, signal: MomentumSignal) -> str:
    # Content-derived (no clock) so a resumed or replayed run reproduces the same id.
    payload = (
        f"{market.market_id}|{causal_event_id}|"
        f"{signal.direction}|{signal.start.price}|{signal.end.price}"
    )
    return f"momentum-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


def _causal_event_id(event: MarketEvent) -> str:
    if event.event_id:
        return event.event_id
    fallback = f"{event.source}:{event.event_type}:{event.provider_timestamp.isoformat()}"
    counter = event.raw_payload.get("local_arrival_counter")
    if counter is not None:
        fallback = f"{fallback}:{counter}"
    return fallback


__all__ = [
    "MOMENTUM_STRATEGY_NAME",
    "MOMENTUM_STRATEGY_VERSION",
    "MomentumConfig",
    "MomentumSignal",
    "MomentumStrategy",
]
