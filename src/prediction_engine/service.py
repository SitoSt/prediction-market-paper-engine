"""Continuous paper-recording orchestration service.

The service wires the market discovery/feed, reference feed, storage
repositories, strategies, risk gate, and paper executor into one deterministic
single-consumer pipeline. Every incoming provider event is persisted to the
append-only raw log BEFORE any derived state runs, so a strategy or execution
failure can never lose the recording. A duplicate provider event (stable id)
that the raw log already holds is skipped entirely rather than re-routed.

Interface note (deviation from the plan's ``run(config) -> None``): the
configuration is injected through the constructor and ``run`` takes the two
per-session inputs, returning the run id::

    await RecordService(config, market_ws_transport=..., discovery_transport=...).run(
        resume_run_id=None, stop_event=None,
    ) -> str

This keeps ``config`` fixed for the service's lifetime while letting callers
seed a resume target and request a graceful stop, which the CLI wires to
SIGINT/SIGTERM. Feeds and the clock are injected so tests never touch the
network or the wall clock.

Latency-faithful execution (record and replay share this code path): with
``latency_ms == 0`` an approved intent executes at once against the book it was
decided on. With ``latency_ms > 0`` it is DEFERRED to ``decision_at + latency``
and executes on the first market event whose ``received_timestamp`` is at or
after that instant, against the book as it stood just BEFORE that event is
applied (which is exactly the book as of the execution instant, because no
event was received in between). Book movement during the latency therefore
changes the fills. The executor is still handed ``decision_at`` and prices the
fill at ``decision_at + latency``. Intents still pending when the session ends
(feed end, stop, failure, end of replay) never execute: they keep their intent
row and are persisted as allowed-but-gated with ``blocked_by =
session_ended_before_execution``; nothing is guessed about a future book. A
restart does not carry pending intents over.

Pending approved intents are counted by the risk snapshot (exposure, with
complete-set legs netted, and cash) and their depth is reserved, so neither the
limits nor the book shown to strategies can be double-spent inside the window.

Stacking policy (paper fills do not move the real book): the service tracks per
run the quantity this session already took at each (token, side, price) level
and shows strategies, risk and executor only the REMAINING visible depth
(``size - taken - reserved by pending intents``). A level is replenished, i.e.
its taken quantity forgotten, by a new snapshot of the token or by a delta that
INCREASES the level's size; a delta that keeps or lowers the size does not.
A level removed from the book forgets its taken quantity.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from prediction_engine.config import AppConfig
from prediction_engine.domain import (
    ApplyResult,
    BookSnapshot,
    BookState,
    Market,
    MarketEvent,
    OrderIntent,
    Position,
    ReferenceFeedAvailability,
    ReferencePrice,
    StrategyRun,
)
from prediction_engine.execution import ExecutionResult, ExecutionStatus, PaperExecutor
from prediction_engine.feeds.reference import (
    ReferencePriceFeed,
    credentials_from_settings,
)
from prediction_engine.risk import (
    BookObservation,
    PortfolioSnapshot,
    RiskDecision,
    RiskEngine,
    RiskReason,
)
from prediction_engine.storage import (
    BookRepository,
    Database,
    EventRepository,
    LedgerRepository,
    MarketRepository,
    OpportunityRepository,
    ReferencePriceRepository,
    RiskDecisionRepository,
)
from prediction_engine.strategies import (
    MOMENTUM_STRATEGY_NAME,
    CompleteSetStrategy,
    MomentumStrategy,
    Strategy,
    StrategyContext,
    config_fingerprint,
)
from prediction_engine.venues.polymarket import (
    FeeAdapter,
    FeeSchedule,
    HttpTransport,
    MarketDiscovery,
    MarketFeed,
    UnknownFee,
    WebSocketTransport,
    book_deltas_from_event,
    book_snapshot_from_event,
)

ZERO = Decimal(0)
# Paper bankrolls are EUR scenarios; the venue settles in quote currency, so the
# service records an explicit parity conversion (1 quote = 1 EUR) rather than
# silently assuming it. Real FX belongs in a later task and is report-visible.
EUR_PER_QUOTE_PARITY = Decimal(1)
BOOK_EVENT_TYPES = frozenset({"book_snapshot", "book_delta"})
RUN_STRATEGY_NAME = "paper-record"
RUN_STRATEGY_VERSION = "1"
DEFAULT_DATABASE_NAME = "paper.db"
REFERENCE_HISTORY_LIMIT = 1000


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def configure_logging(level: str = "INFO") -> None:
    """Attach one structured stdout handler to the project logger."""
    logger = logging.getLogger("prediction_engine")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    logger.propagate = False


@dataclass(frozen=True)
class HealthState:
    """Point-in-time status of the feeds and the paper portfolio."""

    run_id: str | None
    market_connected: bool
    synchronized_tokens: int
    last_market_event_at: datetime | None
    reference_available: bool
    reference_reason: str | None
    last_reference_event_at: datetime | None
    open_positions: int

    def as_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "market_connected": self.market_connected,
            "synchronized_tokens": self.synchronized_tokens,
            "last_market_event_at": self.last_market_event_at.isoformat() if self.last_market_event_at else None,
            "reference_available": self.reference_available,
            "reference_reason": self.reference_reason,
            "last_reference_event_at": self.last_reference_event_at.isoformat() if self.last_reference_event_at else None,
            "open_positions": self.open_positions,
        }

    def as_log_fields(self) -> dict[str, object]:
        return self.as_dict()


class _OfflineReferenceFeed:
    """Stand-in reference feed for replay: available once a stored price has been ingested."""

    def __init__(self, clock: Callable[[], datetime]):
        self._clock = clock
        self._since: datetime | None = None

    def mark_available(self) -> None:
        if self._since is None:
            self._since = self._clock()

    @property
    def availability(self) -> ReferenceFeedAvailability:
        return ReferenceFeedAvailability(
            available=self._since is not None,
            reason=None if self._since is not None else "no reference price replayed yet",
            since=self._since or self._clock(),
        )


@dataclass(frozen=True)
class _PendingExecution:
    """An approved intent waiting for its latency-delayed execution instant."""

    intent: OrderIntent
    market: Market
    decision: RiskDecision
    due_at: datetime


@dataclass
class _TokenBook:
    state: BookState
    provider_timestamp: datetime | None = None
    received_timestamp: datetime | None = None


class RecordService:
    """Owns one continuous record session from feeds to ledger."""

    def __init__(
        self,
        config: AppConfig,
        *,
        database_path: Path | None = None,
        market_ws_transport: WebSocketTransport,
        discovery_transport: HttpTransport,
        reference_ws_transport: WebSocketTransport | None = None,
        strategies: Sequence[Strategy] | None = None,
        clock: Callable[[], datetime] = _utc_now,
        heartbeat_seconds: float = 30.0,
        logger: logging.Logger | None = None,
    ):
        self.config = config
        self.run_id: str | None = None
        self._db_path = database_path or (config.data_dir / DEFAULT_DATABASE_NAME)
        self._market_ws_transport = market_ws_transport
        self._discovery_transport = discovery_transport
        self._reference_ws_transport = reference_ws_transport
        self._clock = clock
        self._heartbeat_seconds = heartbeat_seconds
        self._logger = logger or logging.getLogger("prediction_engine.service")
        self.strategies = list(strategies) if strategies is not None else [
            CompleteSetStrategy(settings=config.strategy),
            MomentumStrategy(settings=config.strategy),
        ]
        self.risk = RiskEngine(limits=config.risk, latency_ms=config.latency_ms, fee_resolver=FeeAdapter().schedule)
        self.executor = PaperExecutor(latency_ms=config.latency_ms, max_book_age_seconds=config.max_book_age_seconds)
        self._db: Database | None = None
        self._markets: dict[str, Market] = {}
        self._token_market: dict[str, str] = {}
        self._retired_market_ids: set[str] = set()
        self._books: dict[str, _TokenBook] = {}
        self._synced_tokens: set[str] = set()
        self._market_connected = False
        self._market_last_event_at: datetime | None = None
        self._reference_feed: ReferencePriceFeed | None = None
        self._reference_history: dict[str, deque[ReferencePrice]] = {}
        self._reference_last_event_at: datetime | None = None
        self._reference_was_usable = False
        self._reference_failure: str | None = None
        self._extra_metrics: dict[str, object] = {}
        self._momentum_disabled_logged = False
        self._live_pairs: dict[str, tuple[str, datetime]] = {}
        self._filled_pair_legs: dict[str, set[str]] = {}
        self._consumed: dict[tuple[str, str, Decimal], Decimal] = {}
        self._pending: list[_PendingExecution] = []
        self._reservations: dict[str, list[tuple[str, str, Decimal, Decimal]]] = {}
        self._day_date: date | None = None
        self._day_start_equity_eur = ZERO
        self._peak_equity_eur = ZERO

    # ------------------------------------------------------------------ setup

    @property
    def is_closed(self) -> bool:
        return self._db is None

    async def run(self, resume_run_id: str | None = None, stop_event: asyncio.Event | None = None) -> str:
        """Record until the feeds end or a stop is requested, then shut down."""
        try:
            self._db = Database.open(self._db_path)
            self._init_repositories()
            try:
                self._start_run(resume_run_id)
            except BaseException:
                self._close_database()
                raise
            try:
                await self._supervise(stop_event)
            except asyncio.CancelledError:
                self._finalize("stopped", "cancelled")
                raise
            except BaseException as exc:
                self._finalize("failed", type(exc).__name__)
                raise
            return self.run_id
        finally:
            await self._close_transports()

    async def _close_transports(self) -> None:
        # Injected transports may own a connection pool (the real httpx client);
        # release it on every exit path, never letting a teardown error mask the run's own outcome.
        for transport in (self._market_ws_transport, self._discovery_transport, self._reference_ws_transport):
            aclose = getattr(transport, "aclose", None)
            if aclose is None:
                continue
            try:
                await aclose()
            except Exception as exc:  # noqa: BLE001
                self._log(logging.WARNING, "transport_close_failed", error=type(exc).__name__, detail=str(exc))

    def _init_repositories(self) -> None:
        assert self._db is not None
        self.events = EventRepository(self._db)
        self.markets = MarketRepository(self._db)
        self.books = BookRepository(self._db)
        self.references = ReferencePriceRepository(self._db)
        self.opportunities = OpportunityRepository(self._db)
        self.risk_decisions = RiskDecisionRepository(self._db)
        self.ledger = LedgerRepository(self._db)

    def _start_run(self, resume_run_id: str | None, *, run_id: str | None = None) -> None:
        started = self._clock()
        if resume_run_id is not None:
            self.run_id = resume_run_id
            loaded = self.ledger.load_run(resume_run_id)
            self.ledger.reopen_run(resume_run_id)
            self.ledger.open_portfolio(
                self.run_id, loaded.run.bankroll, eur_per_quote=EUR_PER_QUOTE_PARITY, conversion_at=loaded.run.started_at,
            )
            self._log(logging.INFO, "run_resumed", positions=len(self.ledger.open_positions(self.run_id)), status=loaded.run.status)
            return
        self.run_id = run_id or f"run-{started:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
        bankroll = Decimal(str(self.config.paper_bankrolls_eur[0]))
        run = StrategyRun(
            run_id=self.run_id, strategy=RUN_STRATEGY_NAME, strategy_version=RUN_STRATEGY_VERSION,
            started_at=started, bankroll=bankroll, status="running", metrics=self._run_metrics(),
        )
        self.ledger.record_run(run)
        self.ledger.open_portfolio(self.run_id, bankroll, eur_per_quote=EUR_PER_QUOTE_PARITY, conversion_at=started)
        self._log(logging.INFO, "run_started", bankroll=str(bankroll))

    def _run_metrics(self) -> dict[str, object]:
        # The recording run mixes strategies; each strategy's versioned config
        # identity is stamped so a report can attribute a run to exact settings.
        return {
            "config_identity": config_fingerprint(self.config),
            "strategies": {strategy.name: strategy.config_identity for strategy in self.strategies},
            "eur_conversion": "parity: 1 quote = 1 EUR (paper assumption, not market data)",
            **self._extra_metrics,
        }

    # ---------------------------------------------------------- offline session

    def begin_offline_session(
        self, markets: Sequence[Market], *, run_id: str, metrics: dict[str, object] | None = None,
    ) -> None:
        """Open a feedless session that replays stored events through the live pipeline.

        Used by replay: the same routing, strategy, risk, executor, and ledger
        code runs as in ``run``, but events come from ``ingest`` and nothing
        touches the network. The injected clock supplies the run's lifecycle times.
        """
        self._extra_metrics = dict(metrics or {})
        self._db = Database.open(self._db_path)
        self._init_repositories()
        try:
            self._start_run(None, run_id=run_id)
            for market in markets:
                self._markets[market.market_id] = market
                for token_id in market.token_ids:
                    self._token_market[token_id] = market.market_id
                self.markets.upsert(market)
        except BaseException:
            self._close_database()
            raise
        self._reference_feed = _OfflineReferenceFeed(self._clock)

    def ingest(self, item: MarketEvent | ReferencePrice) -> None:
        """Route one stored event or reference price exactly as the live loop would."""
        if isinstance(item, ReferencePrice):
            assert isinstance(self._reference_feed, _OfflineReferenceFeed)
            self._reference_feed.mark_available()
            self._accept_reference_price(item)
        else:
            self._process_market_event(item)

    def end_offline_session(self, status: str, stop_reason: str) -> StrategyRun:
        self._finalize(status, stop_reason)
        database = Database.open_readonly(self._db_path)
        try:
            return LedgerRepository(database).load_run(self.run_id).run
        finally:
            database.connection.close()

    # -------------------------------------------------------------- supervise

    async def _supervise(self, stop_event: asyncio.Event | None) -> None:
        # Only the market feed ending or an explicit stop finishes the session;
        # the reference feed may legitimately end at once (no credentials) while
        # book recording continues.
        market_task = asyncio.create_task(self._run_market_feed(), name="market-feed")
        reference_task = asyncio.create_task(self._run_reference_feed(), name="reference-feed")
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(), name="heartbeat")
        tasks = [market_task, reference_task, heartbeat_task]
        stop_task = asyncio.create_task(stop_event.wait(), name="stop-wait") if stop_event is not None else None
        wait_for = [market_task, *([stop_task] if stop_task is not None else [])]
        try:
            await asyncio.wait(wait_for, return_when=asyncio.FIRST_COMPLETED)
        finally:
            # Every exit, including a cancellation delivered to the supervisor
            # itself, reaps the children before the caller closes the database.
            for task in tasks:
                task.cancel()
            if stop_task is not None:
                stop_task.cancel()
            reaped = await asyncio.gather(*tasks, *([stop_task] if stop_task is not None else []), return_exceptions=True)
        results = reaped[: len(tasks)]
        failure: BaseException | None = None
        for task, result in zip(tasks, results, strict=True):
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                self._log(
                    logging.ERROR, "task_failed", task=task.get_name(),
                    error=type(result).__name__, detail=str(result),
                )
                if task is market_task and failure is None:
                    failure = result
        if failure is not None:
            raise failure
        reason = "stop_requested" if stop_event is not None and stop_event.is_set() else "market_feed_ended"
        self._finalize("stopped", reason)

    def _finalize(self, status: str, stop_reason: str) -> None:
        if self._db is None:
            return
        try:
            self._expire_pending()
            try:
                self._mark_open_positions(self._clock())
            except Exception as exc:  # noqa: BLE001 - a marking failure must not block finalizing the run
                self._log(logging.WARNING, "final_mark_failed", error=type(exc).__name__, detail=str(exc))
            self.ledger.close_run(self.run_id, ended_at=self._clock(), status=status, stop_reason=stop_reason)
            self._db.checkpoint()
            self._log(logging.INFO, "run_finished", status=status, stop_reason=stop_reason)
        finally:
            self._close_database()

    def _close_database(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    # ------------------------------------------------------------------ feeds

    async def _run_market_feed(self) -> None:
        interval = self.config.feed.discovery_interval_seconds
        markets = await self._discover_with_retry()
        while not markets:
            self._log(logging.WARNING, "discovery_empty", reason="no target markets found; polling again", retry_in=interval)
            await asyncio.sleep(interval)
            markets = await self._discover_with_retry()
        for market in markets:
            self._register_market(market)
        self._log(logging.INFO, "discovery_complete", markets=len(markets))
        feed = MarketFeed(
            self._market_ws_transport,
            reconnect_initial_seconds=self.config.feed.reconnect_initial_seconds,
            reconnect_max_seconds=self.config.feed.reconnect_max_seconds,
            heartbeat_seconds=10,
        )
        rediscovery = asyncio.create_task(self._rediscovery_loop(feed), name="rediscovery")
        try:
            async for event in feed.subscribe(markets):
                self._process_market_event(event)
        finally:
            # The child must be reaped before the supervisor closes the database.
            rediscovery.cancel()
            await asyncio.gather(rediscovery, return_exceptions=True)
            # The feed only emits an explicit ``disconnected`` event on a
            # reconnectable transport error; a normal end of stream (or any
            # failure) is still a disconnect for health reporting.
            self._market_connected = False
            self._synced_tokens.clear()

    async def _discover_with_retry(self) -> list[Market]:
        """One complete discovery pass; any failure backs off and retries until it works.

        Only cancellation (a stop request reaped by the supervisor) leaves this loop.
        """
        delay = self.config.feed.reconnect_initial_seconds
        attempt = 0
        while True:
            attempt += 1
            try:
                discovery = MarketDiscovery(self._discovery_transport)
                return [market async for market in discovery.list_active_assets(self.config.assets)]
            except Exception as exc:  # noqa: BLE001 - httpx errors, 429/5xx, timeouts, malformed JSON
                self._log(
                    logging.WARNING, "discovery_failed", attempt=attempt,
                    error=type(exc).__name__, detail=str(exc), retry_in=delay,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.config.feed.reconnect_max_seconds)

    def _register_market(self, market: Market) -> None:
        # Upserted with its status at discovery: replay rebuilds markets from this table.
        self._markets[market.market_id] = market
        for token_id in market.token_ids:
            self._token_market[token_id] = market.market_id
        self.markets.upsert(market)

    def _forget_market(self, market: Market) -> None:
        self._markets.pop(market.market_id, None)
        for token_id in market.token_ids:
            self._token_market.pop(token_id, None)
            self._books.pop(token_id, None)
            self._synced_tokens.discard(token_id)
        live = self._live_pairs.pop(market.market_id, None)
        if live is not None:
            self._filled_pair_legs.pop(live[0], None)

    async def _rediscovery_loop(self, feed: MarketFeed) -> None:
        interval = self.config.feed.discovery_interval_seconds
        while True:
            await asyncio.sleep(interval)
            await self._apply_discovery(feed, await self._discover_with_retry())

    async def _apply_discovery(self, feed: MarketFeed, discovered: list[Market]) -> None:
        """Add new markets, subscribe them, and forget finished ones.

        An empty pass is treated as suspect (outage or malformed page) and
        changes nothing, so a flaky response cannot unsubscribe every market.
        """
        if not discovered:
            self._log(logging.WARNING, "discovery_empty", reason="no target markets found; keeping current markets", known=len(self._markets))
            return
        current_ids = {market.market_id for market in discovered}
        # A retired market only needs remembering while the provider still lists it.
        self._retired_market_ids &= current_ids
        added = [
            market for market in discovered
            if market.market_id not in self._markets and market.market_id not in self._retired_market_ids
        ]
        held = {position.market_id for position in self.ledger.open_positions(self.run_id) if position.quantity != ZERO}
        dropped = [
            market for market in list(self._markets.values())
            if market.market_id not in held and (market.market_id not in current_ids or market.status != "open")
        ]
        for market in added:
            self._register_market(market)
        for market in dropped:
            self._forget_market(market)
            if market.market_id in current_ids:
                self._retired_market_ids.add(market.market_id)
        if added or dropped:
            await feed.update_assets(
                add=[token for market in added for token in market.token_ids],
                remove=[token for market in dropped for token in market.token_ids],
            )
            self._log(
                logging.INFO, "discovery_refreshed", added=len(added), dropped=len(dropped), tracked=len(self._markets),
                added_ids=",".join(market.market_id for market in added) or None,
            )

    async def _run_reference_feed(self) -> None:
        if self._reference_ws_transport is None:
            self._log(logging.INFO, "reference_feed_disabled", reason="reference feed transport is not configured")
            return
        credentials = credentials_from_settings(self.config.reference_feed)
        feed = ReferencePriceFeed(
            self._reference_ws_transport,
            credentials=credentials,
            reconnect_initial_seconds=self.config.reference_feed.reconnect_initial_seconds,
            reconnect_max_seconds=self.config.reference_feed.reconnect_max_seconds,
        )
        self._reference_feed = feed
        try:
            async for price in feed.subscribe(list(self.config.assets)):
                self._accept_reference_price(price)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a reference outage must never stop book recording
            # The feed's own availability can still read True when the failure
            # escaped its reconnect loop, so the service pins it unavailable.
            self._reference_failure = f"{type(exc).__name__}: {exc}"
            self._log(logging.ERROR, "reference_feed_failed", error=type(exc).__name__, detail=str(exc))
        finally:
            self._log(logging.INFO, "reference_feed_stopped", reason=self._reference_failure or feed.availability.reason)

    def _accept_reference_price(self, price: ReferencePrice) -> None:
        self.references.record(
            price.symbol, price.provider, price.value_kind, price.price,
            price.provider_timestamp, price.received_timestamp, metadata={"is_snapshot": price.is_snapshot, "source": price.source},
        )
        self.risk.observe_reference(price)
        history = self._reference_history.setdefault(price.symbol, deque(maxlen=REFERENCE_HISTORY_LIMIT))
        history.append(price)
        self._reference_last_event_at = price.received_timestamp
        self._log(logging.DEBUG, "reference_price", symbol=price.symbol, value_kind=price.value_kind)

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self._heartbeat_seconds)
            self._log(logging.INFO, "heartbeat", **self.health().as_log_fields())

    # -------------------------------------------------------- market pipeline

    def _process_market_event(self, event: MarketEvent) -> None:
        if not self.events.append(event):
            # A retried provider event (stable id) is already stored; re-routing
            # it would double-apply book state and re-run strategies.
            self._log(logging.DEBUG, "event_duplicate_ignored", event_type=event.event_type)
            return
        now = event.received_timestamp
        self._market_last_event_at = now
        # Deferred intents due by this event's receipt time execute against the
        # book as it was BEFORE this event changes anything.
        self._execute_due(now)
        try:
            self._route_market_event(event, now)
        finally:
            # The outbox is drained for EVERY persisted event, including
            # connection_state and unknown-market events that never reach a
            # strategy, so a pending opportunity can never be stranded by an
            # early routing return.
            self._drain_outboxes()

    def _route_market_event(self, event: MarketEvent, now: datetime) -> None:
        if event.event_type == "connection_state":
            self._apply_connection_state(event)
            return
        market = self._market_for_event(event)
        if market is None:
            self._log(logging.DEBUG, "event_ignored", event_type=event.event_type)
            return
        if event.event_type == "market_resolved":
            self._mark_market_resolved(event, market)
        self._update_book_state(market, event)
        intents = self._unfundable_pairs_rejected(self._collect_intents(market, event, now), now)
        for intent in intents:
            self._handle_intent(intent, market, now)
        if event.event_type == "market_resolved":
            self._settle_market(event, market, now)

    def _unfundable_pairs_rejected(self, intents: list[OrderIntent], now: datetime) -> list[OrderIntent]:
        """Reject a multi-leg opportunity whole when cash cannot fund every leg.

        Each leg is otherwise risk-checked alone against the cash left, so the
        first leg could fill and the sibling fail, leaving a naked leg.
        """
        groups: dict[str, list[OrderIntent]] = {}
        for intent in intents:
            pair_id = self._constraint(intent, "pair_id")
            if pair_id is not None:
                groups.setdefault(pair_id, []).append(intent)
        rejected: set[str] = set()
        for legs in groups.values():
            if len(legs) < 2:
                continue
            portfolio = self._portfolio_snapshot(now)
            rate = portfolio.eur_per_quote
            if portfolio.available_cash_eur is None or rate is None:
                continue
            cost = sum((leg.quantity * leg.limit_price * rate for leg in legs if leg.side == "buy"), ZERO)
            if cost <= portfolio.available_cash_eur:
                continue
            for leg in legs:
                rejected.add(leg.intent_id)
                self.risk_decisions.record(self.run_id, RiskDecision(
                    intent_id=leg.intent_id, market_id=leg.market_id, allowed=False,
                    reason=RiskReason.INSUFFICIENT_CASH, evaluated_at=now,
                    detail=f"cash {portfolio.available_cash_eur} EUR cannot fund every leg of the pair ({cost} EUR)",
                ))
            self._log(
                logging.INFO, "pair_rejected_insufficient_cash",
                market_id=legs[0].market_id, opportunity_id=self._constraint(legs[0], "opportunity_id"),
            )
        return [intent for intent in intents if intent.intent_id not in rejected]

    def _apply_connection_state(self, event: MarketEvent) -> None:
        state = event.raw_payload.get("state")
        if state == "connected":
            self._market_connected = True
        elif state == "disconnected":
            self._market_connected = False
            self._synced_tokens.clear()
        elif state == "resync_required":
            self._synced_tokens.clear()
        self._log(logging.INFO, "market_feed_state", state=state, detail=event.raw_payload.get("detail"))

    def _market_for_event(self, event: MarketEvent) -> Market | None:
        raw = event.raw_payload
        if event.event_type == "market_resolved":
            # The provider's "market" is the condition id, while markets are keyed by
            # the Gamma id; the winning token id is unambiguous, so it is the fallback.
            market = self._markets.get(str(raw.get("market") or ""))
            if market is None:
                market_id = self._token_market.get(str(raw.get("winning_asset_id") or ""))
                market = self._markets.get(market_id) if market_id is not None else None
            return market
        for token_id in self._event_token_ids(event):
            market_id = self._token_market.get(token_id)
            if market_id is not None:
                return self._markets.get(market_id)
        return None

    @staticmethod
    def _event_token_ids(event: MarketEvent) -> list[str]:
        raw = event.raw_payload
        asset_id = raw.get("asset_id") or raw.get("assetId")
        if asset_id:
            return [str(asset_id)]
        changes = raw.get("price_changes") or raw.get("priceChanges") or []
        if not isinstance(changes, list):
            return []
        return [
            str(change.get("asset_id") or change.get("assetId"))
            for change in changes
            if isinstance(change, dict) and (change.get("asset_id") or change.get("assetId"))
        ]

    def _update_book_state(self, market: Market, event: MarketEvent) -> None:
        if event.event_type == "book_snapshot":
            snapshot = book_snapshot_from_event(event)
            book = self._books.setdefault(snapshot.token_id, _TokenBook(BookState()))
            book.state.apply_snapshot(snapshot)
            self._replenish_token(snapshot.token_id)
            book.provider_timestamp = event.provider_timestamp
            book.received_timestamp = event.received_timestamp
            self._synced_tokens.add(snapshot.token_id)
            self.books.record_snapshot(
                market.market_id, snapshot, event.provider_timestamp, event.received_timestamp, event.event_id,
            )
        elif event.event_type == "book_delta":
            for delta in book_deltas_from_event(event):
                self.books.record_delta(
                    market.market_id, delta, event.provider_timestamp, event.received_timestamp, event.event_id,
                )
                book = self._books.get(delta.token_id)
                if book is None:
                    continue
                side_levels = book.state.bids if delta.side == "bid" else book.state.asks
                previous_size = side_levels.get(delta.price, ZERO)
                outcome = book.state.apply_delta(delta)
                if outcome is ApplyResult.APPLIED and (delta.size > previous_size or delta.size == 0):
                    self._consumed.pop((delta.token_id, "bid" if delta.side == "bid" else "ask", delta.price), None)
                if outcome is ApplyResult.RESYNC_REQUIRED:
                    self._synced_tokens.discard(delta.token_id)
                    self._log(logging.WARNING, "book_resync_required", token_id=delta.token_id)
                    continue
                book.provider_timestamp = event.provider_timestamp
                book.received_timestamp = event.received_timestamp

    def _collect_intents(self, market: Market, event: MarketEvent, now: datetime) -> list[OrderIntent]:
        context = self._build_context(market, now)
        intents: list[OrderIntent] = []
        for strategy in self._active_strategies():
            try:
                intents.extend(strategy.on_event(event, context))
            except Exception as exc:  # noqa: BLE001 - one bad strategy must not stop recording
                self._log(
                    logging.ERROR, "strategy_failed", strategy=strategy.name,
                    market_id=market.market_id, event_type=event.event_type,
                    error=type(exc).__name__, detail=str(exc),
                )
        return intents

    def _build_context(self, market: Market, now: datetime) -> StrategyContext:
        reference = list(self._reference_history.get(market.asset, ())) if market.asset else None
        return StrategyContext(
            run_id=self.run_id, now=now, market=market,
            books={token_id: self._book_observation(market.market_id, token_id) for token_id in market.token_ids},
            reference=reference,
        )

    def _active_strategies(self) -> Iterator[Strategy]:
        usable = self._reference_usable()
        if usable != self._reference_was_usable:
            self._log(logging.INFO, "reference_availability_changed", available=usable, reason=self._reference_reason())
            self._reference_was_usable = usable
            self._momentum_disabled_logged = False
        for strategy in self.strategies:
            if strategy.name == MOMENTUM_STRATEGY_NAME and not usable:
                if not self._momentum_disabled_logged:
                    self._log(logging.INFO, "strategy_disabled", strategy=strategy.name, reason=self._reference_reason())
                    self._momentum_disabled_logged = True
                continue
            yield strategy

    def _reference_usable(self) -> bool:
        return (
            self._reference_feed is not None
            and self._reference_failure is None
            and self._reference_feed.availability.available
        )

    def _reference_reason(self) -> str:
        if self._reference_feed is None:
            return "reference feed transport is not configured"
        if self._reference_failure is not None:
            return self._reference_failure
        return self._reference_feed.availability.reason or "reference feed is unavailable"

    def _drain_outboxes(self) -> None:
        for strategy in self.strategies:
            drain = getattr(strategy, "pop_opportunities", None)
            if drain is None:
                continue
            for opportunity in drain():
                inserted = self.opportunities.record(self.run_id, opportunity)
                self._log(
                    logging.DEBUG, "opportunity_recorded",
                    opportunity_id=opportunity.opportunity_id, market_id=opportunity.market_id, inserted=inserted,
                )

    # -------------------------------------------------------- intent pipeline

    def _handle_intent(self, intent: OrderIntent, market: Market, now: datetime) -> None:
        book = self._book_observation(market.market_id, intent.token_id)
        portfolio = self._portfolio_snapshot(now)
        decision = self.risk.evaluate(intent, market, book, portfolio, now)
        if not decision.allowed:
            self.risk_decisions.record(self.run_id, decision)
            self._log(
                logging.INFO, "risk_rejected", market_id=intent.market_id, intent_id=intent.intent_id,
                reason=decision.reason.value if decision.reason else None,
            )
            return
        pair_id = self._constraint(intent, "pair_id")
        opportunity_id = self._constraint(intent, "opportunity_id")
        gate: str | None = None
        if pair_id is not None and self._pair_gate_blocks(market.market_id, opportunity_id or pair_id, intent.expires_at, now):
            gate = "pair_in_flight"
            self._log(logging.INFO, "pair_in_flight_blocked", market_id=intent.market_id, opportunity_id=opportunity_id or pair_id)
        elif self.ledger.has_fills(self.run_id, intent.intent_id):
            gate = "existing_fills"
        elif any(item.intent.intent_id == intent.intent_id for item in self._pending):
            gate = "pending_execution"
        if gate is not None:
            # The risk verdict was allowed; the gate is persisted alongside it so
            # reports never count a gated intent as executed.
            self.risk_decisions.record(self.run_id, decision.model_copy(update={"blocked_by": gate}))
            self._log(
                logging.INFO, "intent_gated", gate=gate, market_id=intent.market_id,
                intent_id=intent.intent_id, opportunity_id=opportunity_id or pair_id,
            )
            return
        self._log(logging.DEBUG, "risk_allowed", market_id=intent.market_id, intent_id=intent.intent_id)
        self.ledger.record_intent(self.run_id, intent)
        self._register_pair(market, pair_id, opportunity_id, intent)
        if self.config.latency_ms == 0:
            self._execute_intent(intent, market, decision)
            return
        self._reserve_depth(intent, book)
        self._pending.append(_PendingExecution(
            intent=intent, market=market, decision=decision,
            due_at=intent.decision_at + timedelta(milliseconds=self.config.latency_ms),
        ))
        self._log(
            logging.DEBUG, "execution_deferred", market_id=intent.market_id, intent_id=intent.intent_id,
            due_at=self._pending[-1].due_at,
        )

    def _execute_due(self, now: datetime) -> None:
        while self._pending and self._pending[0].due_at <= now:
            item = self._pending.pop(0)
            self._reservations.pop(item.intent.intent_id, None)
            self._execute_intent(item.intent, item.market, item.decision)

    def _expire_pending(self) -> None:
        """Session over: deferred intents never execute and are persisted as gated."""
        pending, self._pending = self._pending, []
        self._reservations.clear()
        for item in pending:
            self.risk_decisions.record(
                self.run_id, item.decision.model_copy(update={"blocked_by": "session_ended_before_execution"}),
            )
            self._log(
                logging.WARNING, "deferred_intent_unexecuted", market_id=item.intent.market_id,
                intent_id=item.intent.intent_id, due_at=item.due_at,
            )

    def _reserve_depth(self, intent: OrderIntent, book: BookObservation) -> None:
        if book.snapshot is None:
            return
        side = "ask" if intent.side == "buy" else "bid"
        self._reservations[intent.intent_id] = [
            (intent.token_id, side, price, quantity)
            for price, quantity in PaperExecutor.plan_levels(intent, book.snapshot)
        ]

    def _replenish_token(self, token_id: str) -> None:
        for key in [key for key in self._consumed if key[0] == token_id]:
            del self._consumed[key]

    def _execute_intent(self, intent: OrderIntent, market: Market, decision: RiskDecision) -> None:
        pair_id = self._constraint(intent, "pair_id")
        opportunity_id = self._constraint(intent, "opportunity_id")
        result = self.executor.execute(
            intent, intent.decision_at,
            self._book_observation(market.market_id, intent.token_id, exclude_intent=intent.intent_id),
            self._fee_schedule(market),
        )
        applied = 0
        shortfall: str | None = None
        side = "ask" if intent.side == "buy" else "bid"
        for fill in result.fills:
            try:
                self.ledger.record_fill(self.run_id, fill)
            except ValueError as exc:
                if not str(exc).startswith("insufficient paper cash"):
                    raise
                # Paper cash running out is an expected financial outcome, not a crash.
                shortfall = str(exc)
                break
            applied += 1
            key = (fill.token_id, side, fill.price)
            self._consumed[key] = self._consumed.get(key, ZERO) + fill.quantity
        if shortfall is not None and applied == 0:
            self.risk_decisions.record(self.run_id, RiskDecision(
                intent_id=intent.intent_id, market_id=intent.market_id, allowed=False,
                reason=RiskReason.INSUFFICIENT_CASH, detail=shortfall, evaluated_at=intent.decision_at,
            ))
            self._log(
                logging.ERROR, "execution_rejected_insufficient_cash",
                market_id=intent.market_id, intent_id=intent.intent_id, detail=shortfall,
            )
            return
        self.risk_decisions.record(self.run_id, decision)
        if shortfall is not None:
            self._log(
                logging.WARNING, "execution_partially_funded",
                market_id=intent.market_id, intent_id=intent.intent_id, detail=shortfall,
            )
        self._log_execution(intent, result)
        self._complete_pair(market, pair_id, opportunity_id, intent, result)

    @staticmethod
    def _constraint(intent: OrderIntent, key: str) -> str | None:
        value = intent.risk_constraints.get(key)
        return value if isinstance(value, str) and value else None

    def _fee_schedule(self, market: Market) -> FeeSchedule | UnknownFee:
        return FeeAdapter().schedule(market)

    def _log_execution(self, intent: OrderIntent, result: ExecutionResult) -> None:
        self._log(
            logging.INFO, "execution_result", market_id=intent.market_id, intent_id=intent.intent_id,
            status=result.status.value, reason=result.reason.value if result.reason else None,
            filled=str(result.filled_quantity),
        )

    def _pair_gate_blocks(self, market_id: str, opportunity_id: str, expires_at: datetime, now: datetime) -> bool:
        live = self._live_pairs.get(market_id)
        if live is None:
            return False
        live_opportunity, live_expires = live
        if now > live_expires:
            self._live_pairs.pop(market_id, None)
            self._filled_pair_legs.pop(live_opportunity, None)
            return False
        return live_opportunity != opportunity_id

    def _register_pair(
        self, market: Market, pair_id: str | None, opportunity_id: str | None, intent: OrderIntent,
    ) -> None:
        # Registered when the intent is approved (not when it fills) so the pair
        # gate also covers the latency window of a deferred first leg.
        if pair_id is None or opportunity_id is None:
            return
        live = self._live_pairs.get(market.market_id)
        if live is None or live[0] != opportunity_id:
            self._live_pairs[market.market_id] = (opportunity_id, intent.expires_at)
            self._filled_pair_legs[opportunity_id] = set()

    def _complete_pair(
        self, market: Market, pair_id: str | None, opportunity_id: str | None,
        intent: OrderIntent, result: ExecutionResult,
    ) -> None:
        if pair_id is None or opportunity_id is None:
            return
        if result.status is ExecutionStatus.FILLED:
            filled = self._filled_pair_legs.setdefault(opportunity_id, set())
            filled.add(intent.token_id)
            if set(market.token_ids) <= filled:
                self._live_pairs.pop(market.market_id, None)
                self._filled_pair_legs.pop(opportunity_id, None)

    # --------------------------------------------------------- health/context

    def _book_observation(
        self, market_id: str, token_id: str, *, exclude_intent: str | None = None,
    ) -> BookObservation:
        book = self._books.get(token_id)
        snapshot = self._visible_snapshot(book, exclude_intent) if book is not None else None
        return BookObservation(
            market_id=market_id,
            token_id=token_id,
            snapshot=snapshot,
            provider_timestamp=book.provider_timestamp if book is not None else None,
            received_timestamp=book.received_timestamp if book is not None else None,
            connected=self._market_connected,
            synchronized=snapshot is not None and token_id in self._synced_tokens,
        )

    def _visible_snapshot(self, book: _TokenBook | None, exclude_intent: str | None = None) -> BookSnapshot | None:
        """The book minus depth this session already took or reserved (see the stacking policy)."""
        if book is None or book.state.token_id is None or book.state.sequence is None:
            return None
        token_id = book.state.token_id
        reserved: dict[tuple[str, Decimal], Decimal] = {}
        for intent_id, levels in self._reservations.items():
            if intent_id == exclude_intent:
                continue
            for level_token, side, price, quantity in levels:
                if level_token == token_id:
                    reserved[(side, price)] = reserved.get((side, price), ZERO) + quantity

        def remaining(side: str, levels: dict[Decimal, Decimal]) -> dict[Decimal, Decimal]:
            visible: dict[Decimal, Decimal] = {}
            for price, size in levels.items():
                left = size - self._consumed.get((token_id, side, price), ZERO) - reserved.get((side, price), ZERO)
                if left > 0:
                    visible[price] = left
            return visible

        return BookSnapshot(
            token_id=token_id, sequence=book.state.sequence,
            bids=remaining("bid", book.state.bids), asks=remaining("ask", book.state.asks),
        )

    def _portfolio_snapshot(self, now: datetime) -> PortfolioSnapshot:
        state = self.ledger.portfolio(self.run_id)
        positions = self.ledger.open_positions(self.run_id)
        quantity_by_market: dict[str, dict[str, Decimal]] = {}
        for position in positions:
            quantity_by_market.setdefault(position.market_id, {})[position.token_id] = position.quantity
        exposure_by_market: dict[str, Decimal] = {}
        equity_quote = state.cash
        for position in positions:
            # Risk limits consume the ledger's NAKED-ONLY exposure, never gross
            # per-leg notional: `potential_loss` is the row's cost basis times
            # the unhedged excess recomputed on every fill, so a fully filled
            # complete-set pair contributes zero. Gross notional would charge a
            # riskless hedged pair against the per-market/aggregate limits and
            # is deliberately not used here (see HANDOFF Task 10).
            if position.exposed:
                exposure_by_market[position.market_id] = (
                    exposure_by_market.get(position.market_id, ZERO) + position.potential_loss
                )
            # The hedged part of a held set stays at cost (its edge is only
            # realized at resolution); the naked excess is marked to the book so
            # unrealized losses move equity and reach the circuit breakers.
            hedged = self._hedged_quantity(position.market_id, quantity_by_market)
            naked = position.quantity - hedged if position.quantity > hedged else ZERO
            mark = self._mark_position(position, now)
            equity_quote += hedged * position.cost_basis + naked * mark
        pending_cash = self._add_pending_exposure(exposure_by_market, quantity_by_market)
        rate = state.eur_per_quote
        market_exposure_eur = {market_id: value * rate for market_id, value in exposure_by_market.items()}
        total_exposure_eur = sum(market_exposure_eur.values(), ZERO)
        equity_eur = equity_quote * rate
        day = now.astimezone(UTC).date()
        if self._day_date != day:
            # The natural UTC day window re-anchors on the first evaluation of a
            # new day (and on restart); intra-day loss before a restart is not
            # retro-credited into the new process.
            self._day_date = day
            self._day_start_equity_eur = equity_eur
            self._peak_equity_eur = equity_eur
        self._peak_equity_eur = max(self._peak_equity_eur, equity_eur)
        daily_loss_eur = self._day_start_equity_eur - equity_eur
        daily_loss_eur = max(daily_loss_eur, ZERO)
        return PortfolioSnapshot(
            market_exposure_eur=market_exposure_eur,
            total_exposure_eur=total_exposure_eur,
            daily_loss_eur=daily_loss_eur,
            peak_equity_eur=self._peak_equity_eur,
            equity_eur=equity_eur,
            eur_per_quote=rate,
            available_cash_eur=(state.cash - pending_cash) * rate if rate is not None else None,
        )

    def _add_pending_exposure(
        self, exposure_by_market: dict[str, Decimal], quantity_by_market: dict[str, dict[str, Decimal]],
    ) -> Decimal:
        """Count approved-but-unexecuted buys as worst-case exposure; returns their cash need.

        Pending complete-set legs are netted like held ones: the quantity a
        pending leg adds to the hedged set is not charged as naked exposure.
        """
        pending_cash = ZERO
        notional: dict[str, dict[str, Decimal]] = {}
        quantity: dict[str, dict[str, Decimal]] = {}
        for item in self._pending:
            intent = item.intent
            if intent.side != "buy":
                continue
            value = intent.quantity * intent.limit_price
            pending_cash += value
            notional.setdefault(intent.market_id, {}).setdefault(intent.token_id, ZERO)
            notional[intent.market_id][intent.token_id] += value
            quantity.setdefault(intent.market_id, {}).setdefault(intent.token_id, ZERO)
            quantity[intent.market_id][intent.token_id] += intent.quantity
        for market_id, per_token in notional.items():
            exposure = sum(per_token.values(), ZERO)
            market = self._markets.get(market_id)
            if market is not None and market.token_ids:
                held = quantity_by_market.get(market_id, {})
                pending = quantity[market_id]
                combined = min(held.get(t, ZERO) + pending.get(t, ZERO) for t in market.token_ids)
                already = min(held.get(t, ZERO) for t in market.token_ids)
                extra = combined - already
                if extra > 0:
                    exposure -= sum((extra * per_token[t] / pending[t] for t in per_token), ZERO)
            exposure_by_market[market_id] = exposure_by_market.get(market_id, ZERO) + max(exposure, ZERO)
        return pending_cash

    def _hedged_quantity(self, market_id: str, quantity_by_market: dict[str, dict[str, Decimal]]) -> Decimal:
        market = self._markets.get(market_id)
        held = quantity_by_market.get(market_id, {})
        if market is None or not market.token_ids or not set(market.token_ids) <= held.keys():
            return ZERO
        return min(held[token_id] for token_id in market.token_ids)

    def _mark_open_positions(self, now: datetime) -> None:
        """Refresh marks at session end so reports do not read marks frozen at the last intent."""
        for position in self.ledger.open_positions(self.run_id):
            self._mark_position(position, now)

    def _mark_position(self, position: Position, now: datetime) -> Decimal:
        """Liquidation value of a long share: the best bid, else the last mark, else cost."""
        book = self._books.get(position.token_id)
        usable = self._market_connected and position.token_id in self._synced_tokens
        if book is not None and book.state.bids and usable:
            mark = max(book.state.bids)
            if not (ZERO <= mark <= Decimal(1)):
                # A bad provider price must never kill the feed through the ledger's range check.
                self._log(logging.WARNING, "mark_out_of_range_skipped", token_id=position.token_id, price=mark)
                return position.mark_price if position.mark_price is not None else position.cost_basis
            if position.mark_price != mark:
                self.ledger.mark_position(self.run_id, position.market_id, position.token_id, mark, now)
            return mark
        return position.mark_price if position.mark_price is not None else position.cost_basis

    def health(self) -> HealthState:
        open_positions = len(self.ledger.open_positions(self.run_id)) if self._db is not None and self.run_id else 0
        return HealthState(
            run_id=self.run_id,
            market_connected=self._market_connected,
            synchronized_tokens=len(self._synced_tokens),
            last_market_event_at=self._market_last_event_at,
            reference_available=self._reference_usable(),
            reference_reason=self._reference_reason() if not self._reference_usable() else None,
            last_reference_event_at=self._reference_last_event_at,
            open_positions=open_positions,
        )

    # --------------------------------------------------------------- resolved

    def _mark_market_resolved(self, event: MarketEvent, market: Market) -> None:
        self._markets[market.market_id] = market.model_copy(update={"status": "resolved"})

    def _settle_market(self, event: MarketEvent, market: Market, now: datetime) -> None:
        market_id = market.market_id
        winning_token_id = str(event.raw_payload.get("winning_asset_id") or "")
        if not market_id or not winning_token_id:
            return
        try:
            payout = self.ledger.resolve_market(self.run_id, market_id, winning_token_id, now)
        except ValueError as exc:
            self._log(logging.WARNING, "market_resolution_skipped", market_id=market_id, reason=str(exc))
            return
        self._log(logging.INFO, "market_resolved", market_id=market_id, payout=str(payout))

    # ----------------------------------------------------------------- logging

    def _log(self, level: int, event: str, **fields: object) -> None:
        parts = [f"event={event}"]
        if self.run_id:
            parts.append(f"run_id={self.run_id}")
        parts.extend(f"{key}={_format(value)}" for key, value in fields.items() if value is not None)
        self._logger.log(level, " ".join(parts))
