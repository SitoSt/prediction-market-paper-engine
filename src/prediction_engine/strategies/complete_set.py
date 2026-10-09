"""Complete-set detector for validated binary markets.

In a validated binary market one YES plus one NO pays ``PAYOUT_PER_PAIR``
(normally 1) at resolution. The detector walks BOTH outcome ask ladders to
the same executable quantity ``q`` and keeps the size only when

``net_edge(q) = q * payout - ask_costs(q) - fees(q)
                - execution_reserve(q) - risk_reserve(q)``

(here ``ask_costs`` is the summed cost of both legs' asks) is strictly
positive and at least the configured strategy-layer minimum
(the risk engine remains the authoritative gate for intents). Every cost
component is preserved on the ``Opportunity`` for reporting, keyed by the
market's own outcome names (lower-cased and sanitized, e.g. ``cost_up`` /
``fees_down`` on an Up/Down market) so labels never assume YES/NO token
order. Fees follow the market's own versioned schedule via the venue
helper; unknown fees block the opportunity outright. No rate, threshold,
or reserve is assumed outside configuration.

Strategies emit PAIRED bounded buy intents tied to the opportunity id, both
legs or neither. A pair is never labelled complete here: completion exists
only once fills confirm both legs downstream (paper executor).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext

from prediction_engine.config import StrategySettings
from prediction_engine.domain import (
    BookSnapshot,
    FeeSchedule,
    Market,
    MarketEvent,
    Opportunity,
    OrderIntent,
)
from prediction_engine.risk import BookObservation
from prediction_engine.venues.polymarket import FeeAdapter, UnknownFee, taker_fee

from .base import StrategyContext, config_fingerprint

COMPLETE_SET_STRATEGY_NAME = "complete_set"
COMPLETE_SET_STRATEGY_VERSION = "1.0.0"
# Structural payout, not a setting: one YES plus one NO of the same binary
# market redeem for exactly 1 on this venue; configurability would be wrong.
PAYOUT_PER_PAIR = Decimal(1)

STRATEGY_DECIMAL_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)

FeeResolver = Callable[[Market], FeeSchedule | UnknownFee]


@dataclass(frozen=True)
class LegWalk:
    """Result of consuming one outcome's ask ladder for one quantity."""

    filled: Decimal
    cost: Decimal
    fees: Decimal
    worst_price: Decimal | None


@dataclass(frozen=True)
class CompleteSetDetection:
    """An executable opportunity plus each leg's worst walked ask price."""

    opportunity: Opportunity
    limits: dict[str, Decimal]


def walk_ask_ladder(asks: Mapping[Decimal, Decimal], quantity: Decimal, schedule: FeeSchedule) -> LegWalk:
    """Consume ask levels cheapest-first for ``quantity`` shares.

    Returns the filled quantity (possibly below ``quantity`` when depth is
    thinner), the acquisition cost, the summed per-level fees under
    ``schedule``, and the worst consumed price.
    """
    filled = Decimal(0)
    cost = Decimal(0)
    fees = Decimal(0)
    worst_price: Decimal | None = None
    for price, level_size in sorted(asks.items()):
        if filled >= quantity:
            break
        take = min(level_size, quantity - filled)
        cost += price * take
        fees += taker_fee(take, price, schedule)
        worst_price = price
        filled += take
    return LegWalk(filled=filled, cost=cost, fees=fees, worst_price=worst_price)


class CompleteSetDetector:
    """Pure calculator: validated market plus both books to an ``Opportunity``.

    Deterministic and clock-free: freshness is judged against the caller's
    ``now``. Refuses stale or unsynchronized books, closed or invalid
    markets, unknown fees, insufficient depth, and non-qualifying sizes.
    """

    def __init__(self, *, settings: StrategySettings, fee_resolver: FeeResolver | None = None):
        self._settings = settings
        self._resolve_fee = fee_resolver or FeeAdapter().schedule
        self._minimum_net_edge = Decimal(str(settings.minimum_net_edge))
        self._execution_reserve = Decimal(str(settings.complete_set_execution_reserve))
        self._risk_reserve = Decimal(str(settings.complete_set_risk_reserve))
        self._max_book_age = timedelta(seconds=settings.complete_set_max_book_age_seconds)

    def evaluate(
        self, market: Market, books: Mapping[str, BookObservation], *, now: datetime, causal_event_id: str,
    ) -> Opportunity | None:
        """Plan-facing wrapper returning just the opportunity."""
        detection = self.detect(market, books, now=now, causal_event_id=causal_event_id)
        return detection.opportunity if detection is not None else None

    def detect(
        self, market: Market, books: Mapping[str, BookObservation], *, now: datetime, causal_event_id: str,
    ) -> CompleteSetDetection | None:
        if not market.rules.strip() or market.status != "open":
            return None
        fee = self._resolve_fee(market)
        if isinstance(fee, UnknownFee):
            return None
        snapshots: list[BookSnapshot] = []
        for token_id in market.token_ids:
            observation = books.get(token_id)
            if observation is None:
                return None
            snapshot = self._usable_snapshot(observation, market, token_id, now)
            if snapshot is None:
                return None
            snapshots.append(snapshot)
        if any(not snapshot.asks for snapshot in snapshots):
            return None
        with localcontext(STRATEGY_DECIMAL_CONTEXT):
            best = self._best_size(market, snapshots, fee)
            if best is None:
                return None
            (net_edge, quantity, gross_edge, fees, execution_reserve, risk_reserve), walks = best
            first_label = _leg_label(market.outcomes[0])
            second_label = _leg_label(market.outcomes[1])
            opportunity = Opportunity(
                opportunity_id=self._opportunity_id(market, causal_event_id, quantity),
                market_id=market.market_id,
                strategy=COMPLETE_SET_STRATEGY_NAME,
                observed_at=now,
                gross_edge=gross_edge,
                net_edge=net_edge,
                size=quantity,
                causal_event_id=causal_event_id,
                costs={
                    f"cost_{first_label}": walks[0].cost,
                    f"cost_{second_label}": walks[1].cost,
                    "gross_cost": walks[0].cost + walks[1].cost,
                    f"fees_{first_label}": walks[0].fees,
                    f"fees_{second_label}": walks[1].fees,
                    "fees": fees,
                    "execution_reserve": execution_reserve,
                    "risk_reserve": risk_reserve,
                },
            )
            return CompleteSetDetection(
                opportunity=opportunity,
                limits={token_id: walk.worst_price for token_id, walk in zip(market.token_ids, walks, strict=True)},
            )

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
            if now - timestamp > self._max_book_age:
                return None
        return snapshot

    def _size_candidates(self, market: Market) -> list[Decimal]:
        step = Decimal(str(self._settings.complete_set_size_step))
        max_size = Decimal(str(self._settings.complete_set_max_size))
        candidates: list[Decimal] = []
        size = step
        while size <= max_size:
            if size >= market.minimum_size:
                candidates.append(size)
            size += step
        return candidates

    def _best_size(
        self, market: Market, snapshots: list[BookSnapshot], fee: FeeSchedule,
    ) -> tuple[tuple[Decimal, ...], list[LegWalk]] | None:
        depths = [sum(snapshot.asks.values()) for snapshot in snapshots]
        best_key: tuple[Decimal, Decimal] | None = None
        best: tuple[tuple[Decimal, ...], list[LegWalk]] | None = None
        for candidate in self._size_candidates(market):
            quantity = min([candidate, *depths])
            if quantity < market.minimum_size:
                continue
            walks = [walk_ask_ladder(snapshot.asks, quantity, fee) for snapshot in snapshots]
            if any(walk.filled < quantity for walk in walks):
                continue
            gross_edge = quantity * PAYOUT_PER_PAIR - walks[0].cost - walks[1].cost
            fees = walks[0].fees + walks[1].fees
            execution_reserve = self._execution_reserve * quantity
            risk_reserve = self._risk_reserve * quantity
            net_edge = gross_edge - fees - execution_reserve - risk_reserve
            if net_edge <= 0 or net_edge < self._minimum_net_edge:
                continue
            key = (net_edge, quantity)
            if best_key is None or key > best_key:
                best_key = key
                best = ((net_edge, quantity, gross_edge, fees, execution_reserve, risk_reserve), walks)
        return best

    @staticmethod
    def _opportunity_id(market: Market, causal_event_id: str, quantity: Decimal) -> str:
        # Content-derived (no clock): the same provider event always yields the same id,
        # so a resumed or replayed run recognizes intents it already filled.
        payload = f"{market.market_id}|{causal_event_id}|{quantity}"
        return f"complete-set-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


class CompleteSetStrategy:
    """Strategy protocol implementation emitting paired complete-set intents."""

    name = COMPLETE_SET_STRATEGY_NAME
    version = COMPLETE_SET_STRATEGY_VERSION
    _BOOK_EVENT_TYPES = frozenset({"book_snapshot", "book_delta"})

    def __init__(self, *, settings: StrategySettings, fee_resolver: FeeResolver | None = None):
        self._settings = settings
        self._detector = CompleteSetDetector(settings=settings, fee_resolver=fee_resolver)
        self._opportunities: list[Opportunity] = []

    @property
    def config_identity(self) -> str:
        return config_fingerprint(self._settings)

    def on_event(self, event: MarketEvent, context: StrategyContext) -> Sequence[OrderIntent]:
        """Return both paired intents for a qualifying opportunity, or none.

        The pair shares one opportunity id; fills of both legs confirm
        completion downstream, never this method.
        """
        if not self._settings.complete_set_enabled or event.event_type not in self._BOOK_EVENT_TYPES:
            return []
        detection = self._detector.detect(
            context.market, context.books, now=context.now, causal_event_id=_causal_event_id(event),
        )
        if detection is None:
            return []
        self._opportunities.append(detection.opportunity)
        return self._paired_intents(detection, context)

    def pop_opportunities(self) -> list[Opportunity]:
        """Drain detected opportunities (for persistence by the orchestrator)."""
        drained, self._opportunities = self._opportunities, []
        return drained

    def _paired_intents(self, detection: CompleteSetDetection, context: StrategyContext) -> list[OrderIntent]:
        opportunity = detection.opportunity
        expires_at = context.now + timedelta(seconds=self._settings.complete_set_intent_ttl_seconds)
        constraints = {
            "net_edge": opportunity.net_edge,
            "opportunity_id": opportunity.opportunity_id,
            "pair_id": opportunity.opportunity_id,
            "strategy": self.name,
            "strategy_version": self.version,
        }
        return [
            OrderIntent(
                intent_id=f"{opportunity.opportunity_id}:{token_id}",
                market_id=context.market.market_id,
                token_id=token_id,
                outcome=outcome,
                side="buy",
                quantity=opportunity.size,
                limit_price=detection.limits[token_id],
                decision_at=context.now,
                expires_at=expires_at,
                risk_constraints=dict(constraints),
            )
            for token_id, outcome in zip(context.market.token_ids, context.market.outcomes, strict=True)
        ]


def _leg_label(outcome: str) -> str:
    """Stable lowercase label so cost keys follow the outcome name, not token order."""
    return "".join(character if character.isalnum() else "_" for character in outcome.lower())


def _causal_event_id(event: MarketEvent) -> str:
    if event.event_id:
        return event.event_id
    fallback = f"{event.source}:{event.event_type}:{event.provider_timestamp.isoformat()}"
    counter = event.raw_payload.get("local_arrival_counter")
    if counter is not None:
        fallback = f"{fallback}:{counter}"
    return fallback
