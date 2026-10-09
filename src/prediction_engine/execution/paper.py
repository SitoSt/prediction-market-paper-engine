"""Deterministic paper executor for one bounded order intent.

The executor advances every intent by the configured latency: execution happens
at ``decision_time + latency_ms`` and is priced exclusively off the book handed
in for that execution instant (``book_at_execution``). The book must be usable
AT execution time — connected, synchronized, for the right market/token, with
provider and receipt timestamps present, not in the future, and no older than
``max_book_age_seconds``. Stale, missing, or unusable books produce a
``REJECTED`` result with a stable reason; they never produce a fill.

Depth walk (V1): visible ask levels (buy) or bid levels (sell) are consumed
cheapest/best-first up to ``min(intent.quantity, available depth)`` under the
intent's price cap. There are no passive queue fills and no simulated
re-quotes: the unfilled remainder is reported, and a second attempt on a
consumed intent is refused. Average price is quantity-weighted; depth slippage
is the adverse distance between the average fill price and the best consumed
level. Fees follow the market's own versioned schedule through the venue's
published taker formula; ``UnknownFee`` is rejected, never treated as zero, and
the exact schedule (rate, formula, currency, version) is persisted on every
fill alongside its calculation inputs (quantity and price).

Expiry: an attempt whose execution instant falls strictly after
``intent.expires_at`` expires the WHOLE intent (zero fills). An attempt exactly
at ``expires_at`` is still inside the intent lifetime (at-limit convention used
across the engine).

Pair coordination records each leg independently through separate ``execute``
calls; the executor never synthesises the other leg. Executor-side in-flight
protection: at most one usable-book attempt per intent id, and at most one live
pair per ``opportunity_id`` (an intent carrying a different ``pair_id`` for an
opportunity whose earlier attempt has not yet expired is refused). Whether a
strategy should re-emit at all remains Tasks 7/8 and orchestration (Task 10).

The executor keeps no clock: time comes only from its arguments, so identical
inputs always produce identical results. All fee, walk, and averaging
arithmetic runs under ``EXECUTION_DECIMAL_CONTEXT`` (50 digits,
``ROUND_HALF_EVEN``), never the caller's ambient decimal context.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from enum import Enum

from pydantic import Field, model_validator

from prediction_engine.domain import BookSnapshot, FeeSchedule, Fill, OrderIntent
from prediction_engine.domain.common import (
    DomainModel,
    NonNegativeDecimal,
    PositiveDecimal,
    ProbabilityPrice,
)
from prediction_engine.risk import BookObservation
from prediction_engine.venues.polymarket import UnknownFee, taker_fee

EXECUTION_DECIMAL_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)

ZERO = Decimal(0)


class ExecutionStatus(str, Enum):
    """Fate of one execution attempt."""

    FILLED = "filled"
    PARTIAL = "partial"
    NO_FILL = "no_fill"
    EXPIRED = "expired"
    REJECTED = "rejected"


class ExecutionReason(str, Enum):
    """Stable machine codes for expiry, rejection, and unfilled outcomes."""

    MISSING_BOOK = "missing_book"
    STALE_BOOK = "stale_book"
    FEED_DISCONNECTED = "feed_disconnected"
    FEED_UNSYNCED = "feed_unsynced"
    UNKNOWN_FEE = "unknown_fee"
    EXPIRED = "expired"
    NO_LIQUIDITY = "no_liquidity"
    DUPLICATE_ATTEMPT = "duplicate_attempt"
    PAIR_IN_FLIGHT = "pair_in_flight"


class ExecutionResult(DomainModel):
    """Outcome of exactly one execution attempt for one intent."""

    intent_id: str = Field(min_length=1)
    status: ExecutionStatus
    decision_at: datetime
    executed_at: datetime
    latency_ms: NonNegativeDecimal
    requested_quantity: PositiveDecimal
    filled_quantity: NonNegativeDecimal = ZERO
    unfilled_quantity: NonNegativeDecimal = ZERO
    average_price: ProbabilityPrice | None = None
    best_price: ProbabilityPrice | None = None
    worst_price: ProbabilityPrice | None = None
    depth_slippage: NonNegativeDecimal | None = None
    total_fee: NonNegativeDecimal = ZERO
    fills: list[Fill] = Field(default_factory=list)
    reason: ExecutionReason | None = None

    @model_validator(mode="after")
    def consistent_totals(self):
        if self.filled_quantity + self.unfilled_quantity != self.requested_quantity:
            raise ValueError("filled_quantity and unfilled_quantity must sum to requested_quantity")
        if bool(self.fills) != (self.filled_quantity > 0):
            raise ValueError("fills are present exactly when quantity was filled")
        if (self.average_price is None) != (not self.fills):
            raise ValueError("average_price is present exactly when fills exist")
        if (self.best_price is None) != (not self.fills) or (self.worst_price is None) != (not self.fills):
            raise ValueError("walked level prices are present exactly when fills exist")
        if (self.depth_slippage is None) != (not self.fills):
            raise ValueError("depth_slippage is present exactly when fills exist")
        if not self.fills and self.total_fee != ZERO:
            raise ValueError("an attempt without fills has zero fee total")
        if self.status is ExecutionStatus.FILLED and self.unfilled_quantity != 0:
            raise ValueError("a filled result has no unfilled remainder")
        if self.status is ExecutionStatus.PARTIAL and not (
            ZERO < self.filled_quantity < self.requested_quantity
        ):
            raise ValueError("a partial result fills a strict part of the request")
        if (
            self.status in (ExecutionStatus.NO_FILL, ExecutionStatus.EXPIRED, ExecutionStatus.REJECTED)
            and (self.fills or self.filled_quantity != 0 or self.reason is None)
        ):
            raise ValueError("an unfilled result carries no fills and requires a reason")
        if self.status in (ExecutionStatus.FILLED, ExecutionStatus.PARTIAL) and self.reason is not None:
            raise ValueError("a filling result carries no cancel or reject reason")
        return self


@dataclass(frozen=True)
class _Attempt:
    """One consumed (usable-book) attempt, used for in-flight protection."""

    expires_at: datetime
    pair_id: str | None
    opportunity_id: str | None


def _linkage(intent: OrderIntent, key: str) -> str | None:
    value = intent.risk_constraints.get(key)
    return value if isinstance(value, str) and value else None


class PaperExecutor:
    """Depth-walking paper executor; stateful only for in-flight protection.

    ``latency_ms`` and ``max_book_age_seconds`` are required configuration-fed
    values (no hidden defaults), mirroring the risk engine's constructor
    contract. Attempts that reach a usable book (filled, partial, or no-fill)
    are consumed; rejected attempts are not, so the caller may retry them with
    a fresher book for the same deterministic execution instant. In-memory
    attempt state does not survive a restart: replaying an identical execution
    stays safe because fill ids are deterministic and the ledger de-duplicates
    them (see ``LedgerRepository.record_fill``).
    """

    def __init__(self, *, latency_ms: int, max_book_age_seconds: float):
        if latency_ms < 0:
            raise ValueError("latency_ms must be non-negative")
        if max_book_age_seconds <= 0:
            raise ValueError("max_book_age_seconds must be positive")
        self._latency = timedelta(milliseconds=latency_ms)
        self._latency_ms = Decimal(latency_ms)
        self._max_book_age = timedelta(seconds=max_book_age_seconds)
        self._attempts: dict[str, _Attempt] = {}

    @property
    def consumed_intent_ids(self) -> frozenset[str]:
        """Intent ids already executed against a usable book in this process."""
        return frozenset(self._attempts)

    def execute(
        self,
        intent: OrderIntent,
        decision_time: datetime,
        book_at_execution: BookObservation,
        fee_schedule: FeeSchedule | UnknownFee,
    ) -> ExecutionResult:
        execution_at = self._validate_inputs(intent, decision_time, book_at_execution)
        self._prune_attempts(execution_at)
        requested = intent.quantity
        base: dict = {
            "intent_id": intent.intent_id,
            "decision_at": decision_time,
            "executed_at": execution_at,
            "latency_ms": self._latency_ms,
            "requested_quantity": requested,
        }

        if execution_at > intent.expires_at:
            return ExecutionResult(
                status=ExecutionStatus.EXPIRED, reason=ExecutionReason.EXPIRED,
                unfilled_quantity=requested, **base,
            )
        if intent.intent_id in self._attempts:
            return self._refused(base, requested, ExecutionReason.DUPLICATE_ATTEMPT)
        if self._pair_in_flight(intent, execution_at):
            return self._refused(base, requested, ExecutionReason.PAIR_IN_FLIGHT)
        if not isinstance(fee_schedule, FeeSchedule):
            return self._refused(base, requested, ExecutionReason.UNKNOWN_FEE)

        snapshot, book_reason = self._execution_book(book_at_execution, execution_at)
        if snapshot is None:
            return self._refused(base, requested, book_reason)

        with localcontext(EXECUTION_DECIMAL_CONTEXT):
            walk = self._walk(intent, snapshot, execution_at, fee_schedule)
            filled = walk["filled"]
            unfilled = requested - filled
            if filled == 0:
                self._record_attempt(intent)
                return ExecutionResult(
                    status=ExecutionStatus.NO_FILL, reason=ExecutionReason.NO_LIQUIDITY,
                    unfilled_quantity=requested, **base,
                )
            average = walk["cost"] / filled
            if intent.side == "buy":
                slippage = average - walk["best"]
            else:
                slippage = walk["best"] - average
            status = ExecutionStatus.FILLED if unfilled == 0 else ExecutionStatus.PARTIAL
            self._record_attempt(intent)
            return ExecutionResult(
                status=status,
                filled_quantity=filled,
                unfilled_quantity=unfilled,
                average_price=average,
                best_price=walk["best"],
                worst_price=walk["worst"],
                depth_slippage=slippage,
                total_fee=walk["fees"],
                fills=self._build_fills(intent, execution_at, walk, status.value),
                **base,
            )

    def _validate_inputs(self, intent: OrderIntent, decision_time: datetime, book: BookObservation) -> datetime:
        if decision_time.tzinfo is None or decision_time.utcoffset() is None:
            raise ValueError("decision_time must be timezone-aware")
        if decision_time != intent.decision_at:
            raise ValueError(
                f"decision_time {decision_time.isoformat()} does not match intent decision_at "
                f"{intent.decision_at.isoformat()}"
            )
        if book.market_id != intent.market_id:
            raise ValueError(f"book market {book.market_id} does not match intent market {intent.market_id}")
        if book.token_id != intent.token_id:
            raise ValueError(f"book token {book.token_id} does not match intent token {intent.token_id}")
        if book.snapshot is not None and book.snapshot.token_id != book.token_id:
            raise ValueError("book snapshot token does not match observation token")
        return decision_time + self._latency

    def _execution_book(self, book: BookObservation, execution_at: datetime) -> tuple[BookSnapshot | None, ExecutionReason]:
        """Re-express Task 7's usability rules for the execution instant.

        Kept local (not imported from the strategy) because execution must not
        depend on the strategy layer and must not borrow the risk engine's
        ``RiskReason`` vocabulary; the checks themselves mirror
        ``CompleteSetDetector._usable_snapshot`` plus the risk gate's feed
        checks, evaluated against the execution instant instead of ``now``.
        """
        if not book.connected:
            return None, ExecutionReason.FEED_DISCONNECTED
        if not book.synchronized:
            return None, ExecutionReason.FEED_UNSYNCED
        snapshot = book.snapshot
        if snapshot is None:
            return None, ExecutionReason.MISSING_BOOK
        for timestamp in (book.provider_timestamp, book.received_timestamp):
            if timestamp is None:
                return None, ExecutionReason.MISSING_BOOK
            if timestamp > execution_at:
                return None, ExecutionReason.STALE_BOOK
            if execution_at - timestamp > self._max_book_age:
                return None, ExecutionReason.STALE_BOOK
        return snapshot, None

    @staticmethod
    def plan_levels(intent: OrderIntent, snapshot: BookSnapshot) -> list[tuple[Decimal, Decimal]]:
        """The (price, quantity) levels an intent would consume from ``snapshot``, best first.

        Pure depth walk under the intent's price cap and quantity; used both by
        the executor and by the service to reserve depth for deferred intents.
        """
        if intent.side == "buy":
            eligible = [(price, size) for price, size in sorted(snapshot.asks.items())
                        if price <= intent.limit_price]
        else:
            eligible = [(price, size) for price, size in sorted(snapshot.bids.items(), reverse=True)
                        if price >= intent.limit_price]
        levels: list[tuple[Decimal, Decimal]] = []
        filled = ZERO
        for price, size in eligible:
            if filled >= intent.quantity:
                break
            quantity = size if filled + size <= intent.quantity else intent.quantity - filled
            levels.append((price, quantity))
            filled += quantity
        return levels

    def _walk(
        self, intent: OrderIntent, snapshot: BookSnapshot, execution_at: datetime, schedule: FeeSchedule,
    ) -> dict:
        taken: list[tuple[Decimal, Decimal, Decimal]] = [
            (price, quantity, taker_fee(quantity, price, schedule))
            for price, quantity in self.plan_levels(intent, snapshot)
        ]
        filled = sum((quantity for _, quantity, _ in taken), ZERO)
        cost = sum((price * quantity for price, quantity, _ in taken), ZERO)
        fees = sum((fee for _, _, fee in taken), ZERO)
        return {
            "taken": taken,
            "filled": filled,
            "cost": cost,
            "fees": fees,
            "best": taken[0][0] if taken else None,
            "worst": taken[-1][0] if taken else None,
            "schedule_dump": schedule.model_dump(mode="json"),
        }

    def _build_fills(
        self, intent: OrderIntent, execution_at: datetime, walk: dict, status: str,
    ) -> list[Fill]:
        schedule_dump = walk["schedule_dump"]
        return [
            Fill(
                fill_id=f"{intent.intent_id}:{index}",
                intent_id=intent.intent_id,
                market_id=intent.market_id,
                token_id=intent.token_id,
                quantity=quantity,
                price=price,
                fee=fee,
                filled_at=execution_at,
                latency_ms=self._latency_ms,
                status=status,
                fee_schedule=schedule_dump,
            )
            for index, (price, quantity, fee) in enumerate(walk["taken"])
        ]

    @staticmethod
    def _refused(base: dict, requested: Decimal, reason: ExecutionReason) -> ExecutionResult:
        return ExecutionResult(
            status=ExecutionStatus.REJECTED, reason=reason,
            unfilled_quantity=requested, **base,
        )

    def _pair_in_flight(self, intent: OrderIntent, execution_at: datetime) -> bool:
        pair_id = _linkage(intent, "pair_id")
        opportunity_id = _linkage(intent, "opportunity_id")
        if pair_id is None or opportunity_id is None:
            return False
        return any(
            attempt.opportunity_id == opportunity_id
            and attempt.pair_id != pair_id
            and execution_at <= attempt.expires_at
            for attempt in self._attempts.values()
        )

    def _prune_attempts(self, execution_at: datetime) -> None:
        self._attempts = {
            intent_id: attempt
            for intent_id, attempt in self._attempts.items()
            if attempt.expires_at >= execution_at
        }

    def _record_attempt(self, intent: OrderIntent) -> None:
        self._attempts[intent.intent_id] = _Attempt(
            expires_at=intent.expires_at,
            pair_id=_linkage(intent, "pair_id"),
            opportunity_id=_linkage(intent, "opportunity_id"),
        )
