"""Poll GeckoTerminal for new pools and keep sampling them. One request per cycle, never faster than the provider allows."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from prediction_engine.config import MemecoinSettings

from .http import JsonHttp, RateLimitedError
from .models import usd
from .normalize import SOURCE, parse_pool
from .storage import SnapshotRepository

GT_BASE = "https://api.geckoterminal.com/api/v2"
MAX_BACKOFF_SECONDS = 60.0
# Measured live: GeckoTerminal answers 429 with `retry-after: 0`, so a retry at the request interval hit the limit again.
RATE_LIMIT_COOLDOWN_SECONDS = 15.0
PoolKey = tuple[str, str]


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _real_wait(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except TimeoutError:
        pass


@dataclass
class _Tracked:
    created_at: datetime
    last_sampled: datetime


class Collector:
    def __init__(
        self, settings: MemecoinSettings, http: JsonHttp, snapshots: SnapshotRepository, *,
        clock: Callable[[], datetime] = _utcnow,
        wait: Callable[[asyncio.Event, float], Awaitable[None]] = _real_wait,
        logger: logging.Logger | None = None,
    ):
        self._settings = settings
        self._http = http
        self._snapshots = snapshots
        self._clock = clock
        self._wait = wait
        self._logger = logger or logging.getLogger("prediction_engine.memecoin")
        self._tracked: dict[PoolKey, _Tracked] = {}
        self._last_discovery: dict[str, datetime] = {}
        self._turn = 0
        self.stats: Counter[str] = Counter()

    # ------------------------------------------------------------------- cycle

    async def cycle(self) -> None:
        """Make at most one HTTP request: a discovery pass or one sampling batch."""
        networks = self._settings.networks
        order = [networks[(self._turn + offset) % len(networks)] for offset in range(len(networks))]
        now = self._clock()
        for network in order:
            last = self._last_discovery.get(network)
            if last is None or (now - last).total_seconds() >= self._settings.new_pools_poll_seconds:
                self._turn += 1
                await self._discover(network)
                return
        for network in order:
            batch = self._due_batch(network, now)
            if batch:
                self._turn += 1
                await self._sample(network, batch)
                return

    async def _discover(self, network: str) -> None:
        payload = await self._http.get_json(f"{GT_BASE}/networks/{network}/new_pools?page=1")
        received = self._clock()
        self._last_discovery[network] = received
        items = payload.get("data")
        if not isinstance(items, list):
            self.stats["malformed_payload"] += 1
            return
        for item in items:
            self._store(network, item, received, discover=True)

    async def _sample(self, network: str, addresses: list[str]) -> None:
        payload = await self._http.get_json(f"{GT_BASE}/networks/{network}/pools/multi/{','.join(addresses)}")
        received = self._clock()
        items = payload.get("data")
        if not isinstance(items, list):
            self.stats["malformed_payload"] += 1
            for address in addresses:
                self._touch(network, address, received)
            return
        returned: set[str] = set()
        for item in items:
            address = self._store(network, item, received, discover=False)
            if address:
                returned.add(address)
        for address in addresses:
            if address not in returned:
                self.stats["pool_missing"] += 1
                self._touch(network, address, received)

    def _touch(self, network: str, address: str, received: datetime) -> None:
        tracked = self._tracked.get((network, address))
        if tracked is not None:
            tracked.last_sampled = received

    def _store(self, network: str, item: object, received: datetime, *, discover: bool) -> str | None:
        attributes = item.get("attributes") if isinstance(item, dict) else None
        address = attributes.get("address") if isinstance(attributes, dict) else None
        if not isinstance(address, str) or not address:
            self.stats["malformed_item"] += 1
            return None
        self._snapshots.append(network, address, SOURCE, received, item)
        self.stats["snapshots"] += 1
        snapshot = parse_pool(item, network, received)
        if snapshot is None:
            self.stats["malformed_item"] += 1
            return address
        key = (network, address)
        if key in self._tracked:
            self._tracked[key].last_sampled = received
        elif (
            discover
            and snapshot.liquidity_usd >= usd(self._settings.track_min_liquidity_usd)
            and len(self._tracked) < self._settings.max_tracked_pools
        ):
            self._tracked[key] = _Tracked(snapshot.pool_created_at, received)
        return address

    def _due_batch(self, network: str, now: datetime) -> list[str]:
        due: list[tuple[datetime, str]] = []
        for key, tracked in list(self._tracked.items()):
            if key[0] != network:
                continue
            age = (now - tracked.created_at).total_seconds()
            if age > self._settings.track_max_age_seconds:
                del self._tracked[key]
                continue
            interval = (
                self._settings.dense_sample_seconds if age < self._settings.dense_window_seconds
                else self._settings.sparse_sample_seconds
            )
            if (now - tracked.last_sampled).total_seconds() >= interval:
                due.append((tracked.last_sampled, key[1]))
        due.sort()
        return [address for _, address in due[: self._settings.batch_size]]

    # --------------------------------------------------------------------- run

    async def run(self, stop_event: asyncio.Event) -> None:
        interval = self._settings.request_interval_seconds
        backoff = 0.0
        while not stop_event.is_set():
            try:
                await self.cycle()
                backoff = 0.0
                delay = interval
            except asyncio.CancelledError:
                raise
            except RateLimitedError as exc:
                self.stats["rate_limited"] += 1
                delay = max(exc.retry_after, RATE_LIMIT_COOLDOWN_SECONDS)
                self._logger.warning("event=memecoin_rate_limited retry_after=%s", exc.retry_after)
            except Exception as exc:  # noqa: BLE001 - a provider or network failure must never stop the recorder
                self.stats["errors"] += 1
                backoff = min(max(backoff * 2, interval), MAX_BACKOFF_SECONDS)
                delay = backoff
                self._logger.warning("event=memecoin_error error=%s detail=%s backoff=%s", type(exc).__name__, exc, backoff)
            await self._wait(stop_event, delay)
