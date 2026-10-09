"""Replay stored raw events and reference prices through the live paper pipeline.

Replay reuses ``RecordService`` (routing, strategies, risk gate, paper executor,
ledger) in an offline session, so record and replay can never diverge in logic.
It writes a SEPARATE database holding the replay run; the source recording is
opened read-only and never mutated.

Ordering rule (documented tie-break): items are processed by receipt time, the
order the live loop saw them. Market events keep their insertion order at equal
receipt time, and a market event precedes a reference price received at the same
instant. Strategy and execution are deterministic and the lifecycle clock is the
last replayed item's receipt time, so identical input and config give identical
output; changing latency, fees, or depth in the config or data changes it.

Interface note (deviation from the plan's ``run(events, strategy, config, speed)``):
config and strategies are fixed by the constructor, ``run`` takes the item
stream, ``speed`` and the run's start time. No stochastic stress model exists yet,
so there is nothing to seed; baseline execution is fully deterministic.
"""

from __future__ import annotations

import asyncio
import heapq
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from datetime import datetime
from pathlib import Path

from prediction_engine.config import AppConfig
from prediction_engine.domain import Market, MarketEvent, ReferencePrice, StrategyRun
from prediction_engine.service import RecordService
from prediction_engine.storage import (
    Database,
    EventRepository,
    ReferencePriceRepository,
)
from prediction_engine.strategies import Strategy

ReplayItem = MarketEvent | ReferencePrice


class _OfflineTransport:
    """Replay never touches the network; any use is a bug."""

    async def connect(self, url: str):
        raise RuntimeError("replay is offline")

    async def get_json(self, path: str, params: dict[str, object]):
        raise RuntimeError("replay is offline")


def _order_key(item: ReplayItem) -> tuple[datetime, int]:
    # Market events (0) sort before a reference price (1) received at the same instant.
    return (item.received_timestamp, 0 if isinstance(item, MarketEvent) else 1)


def load_replay_items(source: Database, start: datetime, end: datetime) -> Iterator[ReplayItem]:
    """Merge stored market events and reference prices into one receipt-ordered stream."""
    events = EventRepository(source).iter_replay(start, end)
    prices = ReferencePriceRepository(source).iter_range(start, end)
    # heapq.merge is stable across iterables, so the key's tuple only needs the instant and the stream rank.
    return heapq.merge(events, prices, key=_order_key)


class ReplayRunner:
    """Runs one replay into its own database and returns the finished ``StrategyRun``."""

    def __init__(
        self,
        config: AppConfig,
        *,
        markets: Sequence[Market],
        database_path: Path,
        strategies: Sequence[Strategy] | None = None,
        run_id: str,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        metrics: dict[str, object] | None = None,
    ):
        self._markets = list(markets)
        self._sleep = sleep
        self._run_id = run_id
        self._metrics = {"mode": "replay", **(metrics or {})}
        self._now: datetime | None = None
        self.warnings: list[str] = []
        if Path(database_path).exists():
            raise FileExistsError(f"replay database already exists: {database_path}")
        self._service = RecordService(
            config,
            database_path=Path(database_path),
            market_ws_transport=_OfflineTransport(),
            discovery_transport=_OfflineTransport(),
            strategies=strategies,
            clock=self._clock,
        )

    def _clock(self) -> datetime:
        assert self._now is not None
        return self._now

    async def run(self, items: Iterable[ReplayItem], speed: float = 0.0, *, started_at: datetime) -> StrategyRun:
        """Replay ``items``; ``speed`` 0 is instantaneous, positive scales the recorded inter-event delays."""
        if speed < 0:
            raise ValueError("speed must be non-negative")
        self._now = started_at
        self._service.begin_offline_session(self._markets, run_id=self._run_id, metrics=self._metrics)
        previous = started_at
        self.warnings = []
        saw_state = False
        saw_item = False
        try:
            for item in items:
                moment = item.received_timestamp
                if speed > 0 and moment > previous:
                    await self._sleep((moment - previous).total_seconds() / speed)
                previous = max(previous, moment)
                self._now = previous
                saw_item = True
                if isinstance(item, MarketEvent) and (
                    item.event_type == "book_snapshot"
                    or (item.event_type == "connection_state" and item.raw_payload.get("state") == "connected")
                ):
                    saw_state = True
                self._service.ingest(item)
        except BaseException as exc:
            self._service.end_offline_session("failed", type(exc).__name__)
            raise
        if saw_item and not saw_state:
            self.warnings.append(
                "no connection or book snapshot event falls in the range: the books were never built, so no "
                "intent can fill; start the range at or before a (re)connect"
            )
        return self._service.end_offline_session("completed", "replay_complete")
