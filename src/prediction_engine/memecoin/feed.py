"""Operator v2 feed: universe pools + open positions watched under a request budget. Raw first, parse second."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from prediction_engine.storage import Database

from .feed_storage import FeedRepository
from .http import RateLimitedError
from .models import PoolSnapshot
from .normalize import DEX_SOURCE, parse_dexscreener_pair
from .storage import SnapshotRepository
from .verification import Verifier, VerifyState
from .watch import PoolKey, RateBudget, SolUsdTracker, WatchScheduler

NETWORK = "solana"
IDLE_SECONDS = 2.0
ERROR_WAIT_SECONDS = 5.0


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _real_wait(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except TimeoutError:
        pass


class Feed:
    def __init__(self, settings, *, dex, gecko, jupiter, database: Database,
                 open_positions: Callable[[], set[PoolKey]] = lambda: set(),
                 on_snapshot: Callable[[PoolSnapshot], None] | None = None,
                 on_verification: Callable[[PoolKey, VerifyState], None] | None = None,
                 clock=_utcnow, budget: RateBudget | None = None, logger=None):
        self._settings, self._clock = settings, clock
        self.budget = budget or RateBudget(settings.dex_requests_per_minute, settings.rate_limit_cooldown_seconds)
        self._dex, self._gecko, self._jupiter = dex, gecko, jupiter
        self._snapshots = SnapshotRepository(database)
        self._store = FeedRepository(database)
        self._open_positions, self._on_snapshot, self._on_verification = open_positions, on_snapshot, on_verification
        self._logger = logger or logging.getLogger("prediction_engine.memecoin")
        self.scheduler = WatchScheduler(settings)
        self.verifier = Verifier(settings)
        self.sol_usd = SolUsdTracker(timedelta(seconds=settings.reference_max_age_seconds))
        self.stats: Counter[str] = Counter()
        self._mint_of: dict[PoolKey, str] = {}
        self.scheduler.restore(self._store.load_watches())

    def use_universe(self, pins: dict[str, str]) -> None:
        """mint -> pinned pool address. Replaces the sweep set; keeps watch state of pools that stay."""
        self._mint_of = {(NETWORK, pool): mint for mint, pool in pins.items()}
        self.scheduler.set_universe(set(self._mint_of))
        for key, mint in self._mint_of.items():
            self.scheduler.watch(key).mint = mint

    async def step(self) -> float:
        """One scheduling decision, at most one DexScreener call. Only cancellation escapes."""
        try:
            now = self._clock()
            wait = self.budget.wait_seconds(now)
            if wait > 0:
                return min(wait, 60.0)
            batch = self.scheduler.next_batch(now, self._open_positions())
            if batch is None:
                return IDLE_SECONDS
            return await self._fetch(batch, now)
        except (asyncio.CancelledError, sqlite3.Error):
            raise
        except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
            self.stats["errors"] += 1
            self._logger.warning("event=feed_step_error error_type=%s", type(error).__name__)
            return ERROR_WAIT_SECONDS

    async def run(self, stop_event: asyncio.Event, wait=_real_wait) -> None:
        while not stop_event.is_set():
            try:
                delay = await self.step()
            except asyncio.CancelledError:
                raise
            except sqlite3.Error as error:
                self._logger.error("event=feed_storage_error error=%s", type(error).__name__)
                raise
            except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
                self.stats["errors"] += 1
                self._logger.warning("event=feed_step_error error_type=%s", type(error).__name__)
                delay = ERROR_WAIT_SECONDS
            if delay:
                await wait(stop_event, delay)
            else:
                await asyncio.sleep(0)

    async def _fetch(self, batch, now: datetime) -> float:
        reference = self._settings.reference_sol_pool
        addresses = list(dict.fromkeys([pool for _, pool in batch.pools] + [reference]))
        requested = set(addresses)
        self.budget.record(now)
        try:
            items = await self._dex.pairs(addresses)
        except RateLimitedError:
            self.stats["rate_limited"] += 1
            self.budget.penalize(now)
            self._logger.warning("event=feed_rate_limited")
            return 0.0
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
            self.stats["errors"] += 1
            self._logger.warning("event=feed_dex_error error_type=%s", type(error).__name__)
            return ERROR_WAIT_SECONDS
        received = self._clock()
        seen: set[PoolKey] = set()
        reference_usable = False
        processed: set[str] = set()
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            address = item.get("pairAddress")
            if not isinstance(address, str) or address not in requested:
                continue
            self._snapshots.append(NETWORK, address, DEX_SOURCE, received, item)     # raw first
            self.stats["snapshots"] += 1
            if address in processed:
                continue                                     # duplicate: recorded above, processed once (first wins)
            processed.add(address)
            snapshot = parse_dexscreener_pair(item, received)
            if snapshot is None:
                self.stats["unusable_item"] += 1
                continue
            if address == reference:
                self.sol_usd.update(snapshot)
                reference_usable = True
                continue
            key = (NETWORK, address)
            expected = self._mint_of.get(key)
            if expected is not None and snapshot.token_address != expected:
                self.stats["orientation_mismatch"] += 1
                continue
            seen.add(key)
            self._emit(snapshot)
        self.scheduler.mark_attempt(batch.pools, received)
        pools = [key for key in batch.pools if key[1] != reference]
        if not reference_usable and any(key not in seen for key in pools):
            self.stats["feed_anomaly"] += 1
        for key in pools:
            watch = self.scheduler.watch(key)
            if key in self._mint_of:
                watch.mint = self._mint_of[key]
            before = watch.state
            if key in seen:
                after = self.verifier.primary(watch, True, received)
            elif reference_usable:
                after = self.verifier.primary(watch, False, received)
            else:
                continue                                     # canary failed: nobody is charged
            if after is not before:
                self._notify(key, after)
        for key in batch.pools:
            self._store.save_watch(self.scheduler.watch(key))
        await self._verify_due(received)
        return 0.0

    async def _verify_due(self, now: datetime) -> None:
        reference = self._settings.reference_sol_pool
        tracked = {key for key in self._open_positions() | set(self._mint_of) if key[1] != reference}
        for watch in self.scheduler.watches(sorted(tracked)):
            if not self.verifier.secondary_due(watch, now):
                continue
            key = (watch.network, watch.pool_address)
            try:
                result = await self._gecko.check_pool(watch.pool_address)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - one failing check must not block the others
                self.stats["verify_errors"] += 1
                self._logger.warning("event=feed_verify_error error_type=%s", type(error).__name__)
                continue
            before = watch.state
            after = self.verifier.secondary(watch, result, now)
            self._store.save_watch(watch)
            if after is not before:
                self._notify(key, after)

    def _emit(self, snapshot: PoolSnapshot) -> None:
        if self._on_snapshot is None:
            return
        try:
            self._on_snapshot(snapshot)
        except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
            self.stats["callback_errors"] += 1
            self._logger.warning("event=feed_callback_error error_type=%s", type(error).__name__)

    def _notify(self, key: PoolKey, state: VerifyState) -> None:
        if self._on_verification is None:
            return
        try:
            self._on_verification(key, state)
        except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
            self.stats["callback_errors"] += 1
            self._logger.warning("event=feed_callback_error error_type=%s", type(error).__name__)
