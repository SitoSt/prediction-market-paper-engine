"""Risk-gate input and result contracts for one paper run."""

from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import Field, model_validator

from prediction_engine.domain import BookSnapshot
from prediction_engine.domain.common import (
    DomainModel,
    FiniteDecimal,
    NonNegativeDecimal,
)


class RiskReason(str, Enum):
    """Machine-stable rejection codes recorded verbatim in reports."""

    KILL_SWITCH_TRIPPED = "kill_switch_tripped"
    DAILY_LOSS_EXCEEDED = "daily_loss_exceeded"
    DRAWDOWN_EXCEEDED = "drawdown_exceeded"
    MARKET_RULES_INVALID = "market_rules_invalid"
    MARKET_NOT_OPEN = "market_not_open"
    UNKNOWN_FEE = "unknown_fee"
    FEED_DISCONNECTED = "feed_disconnected"
    FEED_UNSYNCED = "feed_unsynced"
    FEED_STALE = "feed_stale"
    DATA_AGE_EXCEEDED = "data_age_exceeded"
    REFERENCE_STALE = "reference_stale"
    INVALID_BANKROLL_CONVERSION = "invalid_bankroll_conversion"
    EXCESSIVE_LATENCY = "excessive_latency"
    INSUFFICIENT_EDGE = "insufficient_edge"
    PER_ORDER_LIMIT_EXCEEDED = "per_order_limit_exceeded"
    PER_MARKET_LIMIT_EXCEEDED = "per_market_limit_exceeded"
    AGGREGATE_LIMIT_EXCEEDED = "aggregate_limit_exceeded"
    CROSSED_BOOK = "crossed_book"
    EXCESSIVE_SPREAD = "excessive_spread"
    INSUFFICIENT_LIQUIDITY = "insufficient_liquidity"
    EXCESSIVE_SLIPPAGE = "excessive_slippage"
    INSUFFICIENT_CASH = "insufficient_cash"


class BookObservation(DomainModel):
    """Risk's read-only view of one outcome book at evaluation time.

    ``connected`` reflects market-feed connection state and ``synchronized``
    whether a fresh snapshot has arrived since the last (re)connect. Without a
    synchronized snapshot no intent for that token is evaluated.
    """

    market_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    snapshot: BookSnapshot | None = None
    provider_timestamp: datetime | None = None
    received_timestamp: datetime | None = None
    connected: bool = True
    synchronized: bool = False


class PortfolioSnapshot(DomainModel):
    """Account-state snapshot the risk engine consumes; it never mutates it.

    ``eur_per_quote`` converts quote-currency notional (USDC/USD share prices)
    into the EUR-denominated limits; when it is absent, zero or non-finite the
    engine rejects intents with ``INVALID_BANKROLL_CONVERSION`` instead of
    guessing a conversion.

    Contract (defined here because the engine enforces it every evaluation):

    - ``daily_loss_eur`` is the realized paper loss over the **current UTC
      calendar day**, as of the ``now`` passed to the evaluation. The window
      is owned by the caller: the engine compares the value to the limit and
      never recomputes a calendar window.
    - ``peak_equity_eur`` is the running maximum equity since the run started
      and is **never reset mid-run**; the engine's drawdown check is
      ``peak_equity_eur - equity_eur`` (clamped at zero).
    - ``total_exposure_eur`` and ``market_exposure_eur`` MUST include
      approved-but-unfilled intent exposure (pending orders). The engine is
      stateless about fills, so the caller refreshes the snapshot between
      evaluations with every pending approved intent already counted.
    - ``available_cash_eur`` is the paper cash left to fund buys; when set, a
      buy whose order value exceeds it is rejected as ``INSUFFICIENT_CASH``.
      ``None`` skips the gate (callers that do not track cash).
    """

    market_exposure_eur: dict[str, NonNegativeDecimal] = Field(default_factory=dict)
    total_exposure_eur: NonNegativeDecimal = Decimal(0)
    daily_loss_eur: NonNegativeDecimal = Decimal(0)
    peak_equity_eur: NonNegativeDecimal = Decimal(0)
    equity_eur: FiniteDecimal = Decimal(0)
    eur_per_quote: Decimal | None = None
    available_cash_eur: NonNegativeDecimal | None = None


class RiskDecision(DomainModel):
    """Outcome of one intent evaluation, persisted for later reports."""

    intent_id: str = Field(min_length=1)
    market_id: str = Field(min_length=1)
    allowed: bool
    reason: RiskReason | None = None
    detail: str | None = None
    evaluated_at: datetime
    tripped_by: RiskReason | None = None
    # Set by the orchestrator when an allowed verdict was stopped by a
    # non-risk gate (e.g. pair in flight); the risk verdict itself stays allowed.
    blocked_by: str | None = None

    @model_validator(mode="after")
    def align_reason_with_outcome(self):
        if self.allowed and (self.reason is not None or self.tripped_by is not None):
            raise ValueError("an allowed decision carries no reason or trip")
        if self.blocked_by is not None and not self.allowed:
            raise ValueError("only an allowed decision can be blocked by a non-risk gate")
        if not self.allowed and self.reason is None:
            raise ValueError("a rejected decision requires a reason")
        if self.reason is RiskReason.KILL_SWITCH_TRIPPED and self.tripped_by is None:
            raise ValueError("a kill-switch decision requires the reason that tripped it")
        return self