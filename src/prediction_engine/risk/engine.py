"""Deterministic risk gate, limits, and kill switch for one paper run.

The engine is bound to a single paper run. The kill switch can only be cleared
by constructing a fresh engine for a new run; there is no mid-run un-trip.
``evaluate`` reads only its arguments and engine state (``evaluate`` may mutate
that state by tripping the kill switch), so the same state plus the same input
always produce the same output. It never calls the clock.

All money arithmetic runs under ``RISK_DECIMAL_CONTEXT`` (50 digits), never the
caller's ambient ``decimal`` context.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, InvalidOperation, localcontext

from prediction_engine.config import RiskLimits
from prediction_engine.domain import Market, OrderIntent, ReferencePrice
from prediction_engine.venues.polymarket import FeeAdapter, FeeSchedule, UnknownFee

from .models import BookObservation, PortfolioSnapshot, RiskDecision, RiskReason

RISK_DECIMAL_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)


def _decimal_limit(value: float) -> Decimal:
    """Configuration floats become fixed Decimals; no float arithmetic is used."""
    return Decimal(str(value))


def _age_seconds(delta: timedelta) -> Decimal:
    """Elapsed time as an exact Decimal, rounded to ``RISK_DECIMAL_CONTEXT``."""
    microseconds = delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds
    return Decimal(microseconds) / Decimal(1_000_000)


def _as_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation:
            return None
    return None


class RiskEngine:
    """Intent gate applying every configured limit plus feed and market validity.

    Check order (first failure wins): kill switch, daily loss, drawdown, market
    rules, market status, fee schedule, feed connection, book synchronization,
    feed staleness (receipt age, including future-dated receipts), provider
    data age (including future-dated books), required reference data, latency,
    net edge, bankroll conversion, per-order size, per-market exposure,
    aggregate exposure, crossed book, spread width, liquidity (minimum depth
    and order quantity), and walk slippage.

    Boundary semantics: order/exposure/edge/spread/slippage/latency/data-age
    limits allow a value exactly at the limit and reject only when it is
    exceeded; daily-loss and drawdown limits trip the circuit breaker when the
    loss reaches the configured maximum ("greater or equal"); any negative book
    spread (best ask below best bid) is rejected as ``crossed_book``.
    """

    def __init__(self, *, limits: RiskLimits, latency_ms: int, fee_resolver: Callable[[Market], FeeSchedule | UnknownFee] | None = None):
        if latency_ms < 0:
            raise ValueError("latency_ms must be non-negative")
        self._max_order_eur = _decimal_limit(limits.max_order_eur)
        self._max_market_exposure_eur = _decimal_limit(limits.max_market_exposure_eur)
        self._max_aggregate_exposure_eur = _decimal_limit(limits.max_aggregate_exposure_eur)
        self._max_daily_loss_eur = _decimal_limit(limits.max_daily_loss_eur)
        self._max_drawdown_eur = _decimal_limit(limits.max_drawdown_eur)
        self._max_data_age = _decimal_limit(limits.max_data_age_seconds)
        self._minimum_net_edge = _decimal_limit(limits.minimum_net_edge)
        self._max_spread = _decimal_limit(limits.max_spread)
        self._max_slippage = _decimal_limit(limits.max_slippage)
        self._min_book_depth = _decimal_limit(limits.min_book_depth)
        self._max_latency = timedelta(milliseconds=latency_ms)
        self._resolve_fee = fee_resolver or FeeAdapter().schedule
        self._tripped: RiskReason | None = None
        self._reference_at: dict[str, datetime] = {}

    @property
    def tripped(self) -> RiskReason | None:
        """Reason the run's kill switch is open, or ``None`` while it trades."""
        return self._tripped

    def trip(self, reason: RiskReason) -> None:
        """Open the kill switch; the first reason is retained for the run."""
        if self._tripped is None:
            self._tripped = reason

    def observe_reference(self, price: ReferencePrice) -> None:
        """Record the latest accepted reference price receipt for a symbol."""
        self._reference_at[price.symbol] = price.received_timestamp

    def evaluate(
        self,
        intent: OrderIntent,
        market: Market,
        book: BookObservation,
        portfolio: PortfolioSnapshot,
        now: datetime,
    ) -> RiskDecision:
        self._check_inputs(intent, market, book, now)
        with localcontext(RISK_DECIMAL_CONTEXT):
            rejection = (
                self._kill_switch(intent, now)
                or self._circuit_breakers(intent, portfolio, now)
                or self._market_validity(intent, market, now)
                or self._fees(intent, market, now)
                or self._feed(intent, book, now)
                or self._reference(intent, market, now)
                or self._latency(intent, now)
                or self._edge(intent, now)
                or self._sizing(intent, portfolio, now)
                or self._execution_quality(intent, book, now)
            )
            if rejection is not None:
                return rejection
            return RiskDecision(intent_id=intent.intent_id, market_id=intent.market_id, allowed=True, evaluated_at=now)

    @staticmethod
    def _check_inputs(intent: OrderIntent, market: Market, book: BookObservation, now: datetime) -> None:
        if now.tzinfo is None or now.tzinfo.utcoffset(now) is None:
            raise ValueError("now must be timezone-aware")
        if market.market_id != intent.market_id:
            raise ValueError(f"market {market.market_id} does not match intent market {intent.market_id}")
        if book.market_id != intent.market_id:
            raise ValueError(f"book market {book.market_id} does not match intent market {intent.market_id}")
        if book.token_id != intent.token_id:
            raise ValueError(f"book token {book.token_id} does not match intent token {intent.token_id}")
        if book.snapshot is not None and book.snapshot.token_id != book.token_id:
            raise ValueError(f"book snapshot token does not match observation token {book.token_id}")

    @staticmethod
    def _reject(intent: OrderIntent, now: datetime, reason: RiskReason, detail: str, tripped_by: RiskReason | None = None) -> RiskDecision:
        return RiskDecision(
            intent_id=intent.intent_id, market_id=intent.market_id, allowed=False,
            reason=reason, detail=detail, evaluated_at=now, tripped_by=tripped_by,
        )

    def _kill_switch(self, intent: OrderIntent, now: datetime) -> RiskDecision | None:
        if self._tripped is None:
            return None
        return self._reject(
            intent, now, RiskReason.KILL_SWITCH_TRIPPED,
            f"risk engine is tripped by {self._tripped.value}", tripped_by=self._tripped,
        )

    def _circuit_breakers(self, intent: OrderIntent, portfolio: PortfolioSnapshot, now: datetime) -> RiskDecision | None:
        if portfolio.daily_loss_eur >= self._max_daily_loss_eur:
            self.trip(RiskReason.DAILY_LOSS_EXCEEDED)
            return self._reject(
                intent, now, RiskReason.DAILY_LOSS_EXCEEDED,
                f"daily loss {portfolio.daily_loss_eur} EUR reaches the {self._max_daily_loss_eur} EUR limit",
                tripped_by=RiskReason.DAILY_LOSS_EXCEEDED,
            )
        drawdown = portfolio.peak_equity_eur - portfolio.equity_eur
        if drawdown < 0:
            drawdown = Decimal(0)
        if drawdown >= self._max_drawdown_eur:
            self.trip(RiskReason.DRAWDOWN_EXCEEDED)
            return self._reject(
                intent, now, RiskReason.DRAWDOWN_EXCEEDED,
                f"drawdown {drawdown} EUR reaches the {self._max_drawdown_eur} EUR limit",
                tripped_by=RiskReason.DRAWDOWN_EXCEEDED,
            )
        return None

    def _market_validity(self, intent: OrderIntent, market: Market, now: datetime) -> RiskDecision | None:
        if not market.rules.strip():
            return self._reject(intent, now, RiskReason.MARKET_RULES_INVALID, "market rules are empty")
        if market.status != "open":
            return self._reject(intent, now, RiskReason.MARKET_NOT_OPEN, f"market status is {market.status}")
        return None

    def _fees(self, intent: OrderIntent, market: Market, now: datetime) -> RiskDecision | None:
        fee = self._resolve_fee(market)
        if isinstance(fee, UnknownFee):
            return self._reject(intent, now, RiskReason.UNKNOWN_FEE, fee.reason)
        return None

    def _feed(self, intent: OrderIntent, book: BookObservation, now: datetime) -> RiskDecision | None:
        if not book.connected:
            return self._reject(intent, now, RiskReason.FEED_DISCONNECTED, "market feed is disconnected")
        if book.snapshot is None or not book.synchronized:
            return self._reject(intent, now, RiskReason.FEED_UNSYNCED, "no fresh book snapshot since (re)connect")
        if book.received_timestamp is None:
            return self._reject(intent, now, RiskReason.FEED_STALE, "book update has no receipt timestamp")
        if book.received_timestamp > now:
            return self._reject(intent, now, RiskReason.FEED_STALE, "book update is dated in the future")
        received_age = _age_seconds(now - book.received_timestamp)
        if received_age > self._max_data_age:
            return self._reject(
                intent, now, RiskReason.FEED_STALE,
                f"no book update received for {received_age} seconds (limit {self._max_data_age})",
            )
        if book.provider_timestamp is None:
            return self._reject(intent, now, RiskReason.DATA_AGE_EXCEEDED, "book update has no provider timestamp")
        if book.provider_timestamp > now:
            return self._reject(intent, now, RiskReason.DATA_AGE_EXCEEDED, "book data is dated in the future")
        provider_age = _age_seconds(now - book.provider_timestamp)
        if provider_age > self._max_data_age:
            return self._reject(
                intent, now, RiskReason.DATA_AGE_EXCEEDED,
                f"book data is dated {provider_age} seconds ago (limit {self._max_data_age})",
            )
        return None

    def _reference(self, intent: OrderIntent, market: Market, now: datetime) -> RiskDecision | None:
        if intent.risk_constraints.get("requires_reference") is not True:
            return None
        observed = self._reference_at.get(market.asset) if market.asset else None
        if observed is None:
            return self._reject(
                intent, now, RiskReason.REFERENCE_STALE,
                f"reference price for {market.asset or 'the market asset'} is required but not available",
            )
        if observed > now:
            return self._reject(intent, now, RiskReason.REFERENCE_STALE, "the reference price is dated in the future")
        age = _age_seconds(now - observed)
        if age > self._max_data_age:
            return self._reject(
                intent, now, RiskReason.REFERENCE_STALE,
                f"last reference price for {market.asset} is {age} seconds old (limit {self._max_data_age})",
            )
        return None

    def _latency(self, intent: OrderIntent, now: datetime) -> RiskDecision | None:
        if intent.decision_at > now:
            return self._reject(intent, now, RiskReason.EXCESSIVE_LATENCY, "intent decision time is in the future")
        elapsed = now - intent.decision_at
        if elapsed > self._max_latency:
            elapsed_ms = _age_seconds(elapsed) * 1000
            limit_ms = _age_seconds(self._max_latency) * 1000
            return self._reject(
                intent, now, RiskReason.EXCESSIVE_LATENCY,
                f"intent is {elapsed_ms} ms old (limit {limit_ms} ms)",
            )
        return None

    def _edge(self, intent: OrderIntent, now: datetime) -> RiskDecision | None:
        edge = _as_decimal(intent.risk_constraints.get("net_edge"))
        if edge is None or not edge.is_finite():
            return self._reject(intent, now, RiskReason.INSUFFICIENT_EDGE, "net edge is missing or not a finite number")
        if edge < self._minimum_net_edge:
            return self._reject(
                intent, now, RiskReason.INSUFFICIENT_EDGE,
                f"net edge {edge} is below the {self._minimum_net_edge} minimum",
            )
        return None

    def _sizing(self, intent: OrderIntent, portfolio: PortfolioSnapshot, now: datetime) -> RiskDecision | None:
        rate = portfolio.eur_per_quote
        if rate is None or not rate.is_finite() or rate <= 0:
            return self._reject(
                intent, now, RiskReason.INVALID_BANKROLL_CONVERSION,
                "quote-to-EUR conversion is missing, non-positive, or non-finite",
            )
        order_value_eur = intent.quantity * intent.limit_price * rate
        if order_value_eur > self._max_order_eur:
            return self._reject(
                intent, now, RiskReason.PER_ORDER_LIMIT_EXCEEDED,
                f"order value {order_value_eur} EUR exceeds the {self._max_order_eur} EUR per-order limit",
            )
        if (
            intent.side == "buy"
            and portfolio.available_cash_eur is not None
            and order_value_eur > portfolio.available_cash_eur
        ):
            return self._reject(
                intent, now, RiskReason.INSUFFICIENT_CASH,
                f"order value {order_value_eur} EUR exceeds the {portfolio.available_cash_eur} EUR of available paper cash",
            )
        market_exposure = portfolio.market_exposure_eur.get(intent.market_id, Decimal(0))
        if market_exposure + order_value_eur > self._max_market_exposure_eur:
            return self._reject(
                intent, now, RiskReason.PER_MARKET_LIMIT_EXCEEDED,
                f"market exposure {market_exposure + order_value_eur} EUR exceeds the "
                f"{self._max_market_exposure_eur} EUR per-market limit",
            )
        if portfolio.total_exposure_eur + order_value_eur > self._max_aggregate_exposure_eur:
            return self._reject(
                intent, now, RiskReason.AGGREGATE_LIMIT_EXCEEDED,
                f"aggregate exposure {portfolio.total_exposure_eur + order_value_eur} EUR exceeds the "
                f"{self._max_aggregate_exposure_eur} EUR limit",
            )
        return None

    def _execution_quality(self, intent: OrderIntent, book: BookObservation, now: datetime) -> RiskDecision | None:
        snapshot = book.snapshot
        if snapshot is None:
            return self._reject(intent, now, RiskReason.FEED_UNSYNCED, "no book snapshot to price the intent")
        if snapshot.bids and snapshot.asks:
            best_bid = max(snapshot.bids)
            best_ask = min(snapshot.asks)
            spread = best_ask - best_bid
            if spread < 0:
                return self._reject(
                    intent, now, RiskReason.CROSSED_BOOK,
                    f"book is crossed (best ask {best_ask} below best bid {best_bid})",
                )
            if spread > self._max_spread:
                return self._reject(
                    intent, now, RiskReason.EXCESSIVE_SPREAD,
                    f"book spread {spread} exceeds the {self._max_spread} limit",
                )
        else:
            best_bid = max(snapshot.bids) if snapshot.bids else None
            best_ask = min(snapshot.asks) if snapshot.asks else None

        if intent.side == "buy":
            available = [(price, size) for price, size in snapshot.asks.items() if price <= intent.limit_price]
            best = best_ask
        else:
            available = [(price, size) for price, size in snapshot.bids.items() if price >= intent.limit_price]
            best = best_bid

        depth = sum(size for _, size in available)
        required = max(self._min_book_depth, intent.quantity)
        if depth < required:
            return self._reject(
                intent, now, RiskReason.INSUFFICIENT_LIQUIDITY,
                f"available depth {depth} is below the required {required}",
            )

        filled = Decimal(0)
        proceeds = Decimal(0)
        for price, size in available:
            if filled >= intent.quantity:
                break
            take = size if filled + size <= intent.quantity else intent.quantity - filled
            proceeds += price * take
            filled += take
        vwap = proceeds / intent.quantity
        slippage = vwap - best if intent.side == "buy" else best - vwap
        if slippage > self._max_slippage:
            return self._reject(
                intent, now, RiskReason.EXCESSIVE_SLIPPAGE,
                f"walk slippage {slippage} exceeds the {self._max_slippage} limit",
            )
        return None