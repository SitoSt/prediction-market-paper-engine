"""Operator v2 feed: universe pools + open positions watched under a request budget. Raw first, parse second."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from prediction_engine.storage import Database

from . import addresses as _addresses
from .coverage import coverage_for_day
from .feed_storage import FeedRepository, is_collapse
from .http import RateLimitedError
from .models import PoolSnapshot
from .normalize import DEX_SOURCE, parse_dexscreener_pair
from .pins import MAX_PER_CALL, pin_tokens
from .secondary import SecondaryResult, SecondaryStatus
from .storage import SnapshotRepository
from .universe import evaluate_token, rule_description
from .verification import PoolWatch, Verifier, VerifyState
from .watch import WSOL, Batch, PoolKey, RateBudget, SolUsdTracker, WatchScheduler

NETWORK = "solana"
IDLE_SECONDS = 2.0
ERROR_WAIT_SECONDS = 5.0
UNIVERSE_RETRY_SECONDS = 300.0
COLLAPSE_RETRY_SECONDS = 3600.0
REQUEST_SOURCE = "dexscreener_request"
VERIFICATION_SOURCE = "verification"
WATCH_STATE_SOURCE = "watch_state"           # every verification-state change, recorded before the callback runs


class CallbackFatal(Exception):
    """Raised by a callback (the operator) that must stop the feed instead of being counted and skipped."""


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
                 on_verification: Callable[[PoolKey, VerifyState, datetime], None] | None = None,
                 on_batch_end: Callable[[datetime], None] | None = None,
                 clock=_utcnow, budget: RateBudget | None = None, logger=None):
        self._settings, self._clock = settings, clock
        self.budget = budget or RateBudget(settings.dex_requests_per_minute, settings.rate_limit_cooldown_seconds)
        self._dex, self._gecko, self._jupiter = dex, gecko, jupiter
        self._snapshots = SnapshotRepository(database)
        self._store = FeedRepository(database)
        self._open_positions, self._on_snapshot, self._on_verification = open_positions, on_snapshot, on_verification
        self._on_batch_end = on_batch_end
        self._logger = logger or logging.getLogger("prediction_engine.memecoin")
        self.scheduler = WatchScheduler(settings)
        self.verifier = Verifier(settings)
        self.sol_usd = SolUsdTracker(timedelta(seconds=settings.reference_max_age_seconds))
        self.stats: Counter[str] = Counter()
        self._mint_of: dict[PoolKey, str] = {}
        self._invalid_seen: set[PoolKey] = set()
        self._last_reference_at: datetime | None = None
        self._last_reference_try: datetime | None = None
        self.scheduler.restore(self._store.load_watches())
        self._started = False
        self._next_refresh: datetime | None = None
        self._passed: list[str] = []
        self._pending: list[list[str]] = []
        self._photo_id: int | None = None
        self._coverage_day: date | None = None

    def start(self) -> None:
        """Resume from storage and schedule: universe refresh, pins, watch state, coverage day. No network."""
        now = self._clock()
        self.scheduler.restore(self._store.load_watches())
        latest = self._store.latest_photo()
        if latest is None:
            self._next_refresh = now                        # no photo yet: take one immediately
        else:
            good = self._store.latest_accepted_photo()      # a collapsed photo (schema drift) is evidence, not a universe
            if good is not None:
                self._photo_id = good.photo_id
                self._passed = self._store.passed_mints(good.photo_id)
                self._apply_universe()
            refresh = COLLAPSE_RETRY_SECONDS if good is None or good.photo_id != latest.photo_id \
                else self._settings.universe_refresh_seconds
            self._next_refresh = latest.taken_at + timedelta(seconds=refresh)
        self._pending = []
        self._coverage_day = now.date()
        self._started = True
        self._fill_coverage(now)

    @property
    def pins_pending(self) -> bool:
        """True while queued pin chunks of the current photo are still waiting for a step."""
        return bool(self._pending)

    def use_universe(self, pins: dict[str, str]) -> None:
        """mint -> pinned pool address. Replaces the sweep set; keeps watch state of pools that stay."""
        valid = {mint: pool for mint, pool in pins.items() if _addresses.is_valid_address(pool)}
        self.stats["invalid_address"] += len(pins) - len(valid)
        self._mint_of = {(NETWORK, pool): mint for mint, pool in valid.items()}
        self.scheduler.set_universe(set(self._mint_of))
        for key, mint in self._mint_of.items():
            self.scheduler.watch(key).mint = mint

    async def step(self) -> float:
        """One scheduling decision, at most one DexScreener call. Only cancellation escapes."""
        try:
            now = self._clock()
            if self._started:
                self._roll_coverage(now)
                if self._next_refresh is not None and now >= self._next_refresh:
                    await self.refresh_universe()           # Jupiter is not on the DexScreener budget
            wait = self.budget.wait_seconds(now)
            if wait > 0:
                return min(wait, 60.0)
            batch = self.scheduler.next_batch(now, self._valid_open_positions())
            if batch is not None and batch.has_open:
                return await self._fetch(batch, now)        # open positions beat everything
            if self._pending:
                return await self._pin_step(now)
            if batch is None:
                if self._reference_due(now):
                    self._last_reference_try = now           # an unusable answer must not turn into a request per second
                    return await self._fetch(Batch((), False), now)      # the SOL/USD rate must not go stale
                return IDLE_SECONDS
            return await self._fetch(batch, now)
        except (asyncio.CancelledError, sqlite3.Error, CallbackFatal):
            raise
        except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
            self.stats["errors"] += 1
            self._logger.warning("event=feed_step_error error_type=%s", type(error).__name__)
            return ERROR_WAIT_SECONDS

    def _valid_open_positions(self) -> set[PoolKey]:
        """Open positions with a usable pool address; a malformed one is counted once and never requested."""
        keys = set(self._open_positions())
        valid = {key for key in keys if _addresses.is_valid_address(key[1])}
        for key in keys - valid:
            if key not in self._invalid_seen:
                self._invalid_seen.add(key)
                self.stats["invalid_address"] += 1
        return valid

    def _reference_due(self, now: datetime) -> bool:
        last = max((t for t in (self._last_reference_at, self._last_reference_try) if t is not None), default=None)
        return last is None or now - last >= timedelta(seconds=self._settings.sweep_interval_seconds)

    async def run(self, stop_event: asyncio.Event, wait=_real_wait) -> None:
        while not stop_event.is_set():
            try:
                delay = await self.step()
            except asyncio.CancelledError:
                raise
            except sqlite3.Error as error:
                self._logger.error("event=feed_storage_error error=%s", type(error).__name__)
                raise
            except CallbackFatal:
                raise
            except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
                self.stats["errors"] += 1
                self._logger.warning("event=feed_step_error error_type=%s", type(error).__name__)
                delay = ERROR_WAIT_SECONDS
            if delay:
                await wait(stop_event, delay)
            else:
                await asyncio.sleep(0)

    async def refresh_universe(self) -> int | None:
        """Take a photo of the Jupiter list and queue its passers for pinning. Returns the photo id, None on failure."""
        now = self._clock()
        try:
            tokens = await self._jupiter.verified_tokens()
            evaluations, raw_by_mint = {}, {}
            for token in tokens:
                if not isinstance(token, dict):
                    continue
                evaluation = evaluate_token(token, now, self._settings)
                if not evaluation.mint or evaluation.mint in evaluations:
                    continue                                 # no id, or a repeated id: the first record wins
                evaluations[evaluation.mint] = evaluation
                if evaluation.passed:
                    raw_by_mint[evaluation.mint] = token
            if not evaluations:
                raise ValueError("Jupiter list without usable tokens")      # an outage, never an empty photo
        except (asyncio.CancelledError, sqlite3.Error):
            raise
        except Exception as error:  # noqa: BLE001 - a bad Jupiter answer must not stop the feed
            self.stats["universe_errors"] += 1
            self._next_refresh = now + timedelta(seconds=UNIVERSE_RETRY_SECONDS)
            self._logger.warning("event=feed_universe_error error_type=%s", type(error).__name__)
            return None
        self._next_refresh = now + timedelta(seconds=UNIVERSE_RETRY_SECONDS)     # until the photo is safely stored
        try:
            previous = self._store.latest_photo()           # the immediately preceding photo, collapsed or not
            photo_id = self._store.save_photo(now, list(evaluations.values()), raw_by_mint,
                                              rule_description(self._settings))  # stored even if pinning fails later
        except (asyncio.CancelledError, sqlite3.Error):
            raise
        except Exception as error:  # noqa: BLE001 - a token that cannot be stored must not stop the feed
            self.stats["universe_errors"] += 1
            self._logger.warning("event=feed_universe_error error_type=%s", type(error).__name__)
            return None
        if is_collapse(len(raw_by_mint), previous.tokens_passed if previous else None):
            self.stats["universe_collapse"] += 1            # keep the previous universe and pins; the photo stays as evidence
            self._next_refresh = now + timedelta(seconds=COLLAPSE_RETRY_SECONDS)
            self._logger.warning("event=feed_universe_collapse passed=%d previous=%d", len(raw_by_mint),
                                 previous.tokens_passed if previous else 0)
            return photo_id
        self._photo_id = photo_id
        self._passed = sorted(raw_by_mint)
        self._pending = [self._passed[i:i + MAX_PER_CALL] for i in range(0, len(self._passed), MAX_PER_CALL)]
        self._next_refresh = now + timedelta(seconds=self._settings.universe_refresh_seconds)
        self.stats["photos"] += 1
        if not self._pending:
            self._apply_universe()
        return photo_id

    def _apply_universe(self) -> None:
        pins = self._store.pins()
        self.use_universe({mint: pins[mint].pool_address for mint in self._passed if mint in pins})

    async def _pin_step(self, now: datetime) -> float:
        """One chunk: one CoinGecko call plus at most one DexScreener call, charged to the DexScreener budget."""
        chunk = self._pending.pop(0)
        self.budget.record(self._clock())               # a fresh time: `now` predates a refresh that can take a minute
        try:
            report = await pin_tokens(self._gecko, self._dex, self._store, chunk, photo_id=self._photo_id, now=now,
                                      min_liquidity_usd=self._settings.universe_min_liquidity_usd,
                                      received=self._clock())
        except (asyncio.CancelledError, sqlite3.Error):
            raise
        except Exception as error:  # noqa: BLE001 - the chunk is dropped and retried at the next photo
            self.stats["pin_errors"] += 1
            if isinstance(error, RateLimitedError):
                self.budget.penalize(self._clock())
            self._logger.warning("event=feed_pin_error error_type=%s", type(error).__name__)
            self._finish_pins()
            return ERROR_WAIT_SECONDS
        if report.skipped_cap:
            self.stats["pin_skipped_cap"] += 1
            self._pending = []                               # the monthly cap is spent: retry at the next photo
        self.stats["invalid_address"] += report.invalid
        self.stats["pinned"] += len(report.pinned)
        self.stats["unpinnable"] += len(report.unpinnable)
        self.stats["pin_changed"] += len(report.changed)
        self._finish_pins()
        return 0.0

    def _finish_pins(self) -> None:
        if not self._pending:
            self._apply_universe()

    def _roll_coverage(self, now: datetime) -> None:
        today = now.date()
        if self._coverage_day is None or today <= self._coverage_day:
            return
        self._coverage_day = today
        self._fill_coverage(now)

    def _fill_coverage(self, now: datetime) -> None:
        """A row for every missing UTC day up to yesterday (at most 31 days back); stored days are never rewritten."""
        yesterday = now.date() - timedelta(days=1)
        latest = self._store.latest_photo()
        if latest is None:
            return
        stored = self._store.latest_coverage_day()
        first = stored + timedelta(days=1) if stored is not None else latest.taken_at.astimezone(UTC).date()
        first = max(first, yesterday - timedelta(days=30))
        pins = self._store.pins()
        pools = sorted({pins[mint].pool_address for mint in self._passed if mint in pins})
        entered = {(NETWORK, pins[mint].pool_address): pins[mint].pinned_at for mint in self._passed if mint in pins}
        slot, max_age = self._settings.coverage_slot_seconds, self._settings.coverage_max_age_seconds
        day = first
        while day <= yesterday:
            if not self._store.coverage_stored(day):
                start = datetime(day.year, day.month, day.day, tzinfo=UTC)
                times = self._store.snapshot_times(NETWORK, pools, start - timedelta(seconds=max_age),
                                                   start + timedelta(days=1))
                expected, covered = coverage_for_day(times, day, slot, max_age, entered)
                self._store.save_coverage(day, expected, covered, len(pools), now)
            day += timedelta(days=1)

    async def _fetch(self, batch, now: datetime) -> float:
        reference = self._settings.reference_sol_pool
        addresses = list(dict.fromkeys([pool for _, pool in batch.pools] + [reference]))
        requested = set(addresses)
        now = self._clock()                                  # fresh: the step's `now` predates a refresh that can take a minute
        self.budget.record(now)
        self._snapshots.append(NETWORK, "batch", REQUEST_SOURCE, now, {"addresses": addresses})     # before the request
        try:
            items = await self._dex.pairs(addresses)
        except RateLimitedError:
            self.stats["rate_limited"] += 1
            self.budget.penalize(self._clock())
            self._logger.warning("event=feed_rate_limited")
            return 0.0
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
            self.stats["errors"] += 1
            failed_at = self._clock()
            self._lone_failure_miss(batch, failed_at)
            self.scheduler.mark_failure(batch.pools, failed_at)         # no attempt mark: retry smaller, later
            self._logger.warning("event=feed_dex_error error_type=%s", type(error).__name__)
            return ERROR_WAIT_SECONDS
        received = self._clock()
        seen: set[PoolKey] = set()
        reference_usable = False
        first: dict[str, dict] = {}
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            address = item.get("pairAddress")
            if not isinstance(address, str) or address not in requested:
                continue
            self._snapshots.append(NETWORK, address, DEX_SOURCE, received, item)     # raw first: every returned item
            self.stats["snapshots"] += 1
            first.setdefault(address, item)                  # duplicate: recorded above, processed once (first wins)
        parsed = {address: parse_dexscreener_pair(item, received) for address, item in first.items()}
        reference_snapshot = parsed.get(reference)
        if reference_snapshot is not None:                   # the reference goes first: same-batch pools use this rate
            if not self.sol_usd.plausible(reference_snapshot.price_usd) and reference_snapshot.token_address == WSOL:
                self.stats["reference_implausible"] += 1
            elif self.sol_usd.update(reference_snapshot):
                reference_usable = True
                self._last_reference_at = received
        for address, snapshot in parsed.items():
            if snapshot is None:
                self.stats["unusable_item"] += 1
                continue
            if address == reference:
                continue
            key = (NETWORK, address)
            expected = self._mint_of.get(key) or self.scheduler.watch(key).mint
            if expected is not None and snapshot.token_address != expected:
                self.stats["orientation_mismatch"] += 1
                continue
            seen.add(key)
            self._emit(snapshot)
        if seen:                                             # every pool of the batch is in: the replay marks it too
            self._call(self._on_batch_end, received)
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
                self._notify(key, after, received)
        for key in batch.pools:
            self._store.save_watch(self.scheduler.watch(key))
        await self._verify_due(received)
        return 0.0

    async def _verify_due(self, now: datetime) -> None:
        """At most ONE second-source call per step, for up to 30 due pools (oldest check first)."""
        reference = self._settings.reference_sol_pool
        tracked = {key for key in self._valid_open_positions() | set(self._mint_of) if key[1] != reference}
        due = [watch for watch in self.scheduler.watches(sorted(tracked)) if self.verifier.secondary_due(watch, now)]
        if not due:
            return
        due.sort(key=lambda watch: (watch.last_secondary is not None,
                                    watch.last_secondary or datetime.min.replace(tzinfo=now.tzinfo), watch.pool_address))
        chosen = due[:MAX_PER_CALL]
        try:
            results = await self._gecko.check_pools([watch.pool_address for watch in chosen])
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - a failing check must not block the feed
            self.stats["verify_errors"] += 1
            self._logger.warning("event=feed_verify_error error_type=%s", type(error).__name__)
            return
        recorded: dict[str, dict] = {}
        for watch in chosen:
            key = (watch.network, watch.pool_address)
            result = results.get(watch.pool_address) or SecondaryResult(SecondaryStatus.UNAVAILABLE)
            before = watch.state
            after = self.verifier.secondary(watch, result, now)
            recorded[watch.pool_address] = {
                "status": result.status.value, "liquidity_usd": result.liquidity_usd,
                "price_usd": None if result.price_usd is None else str(result.price_usd), "state": after.value}
            if after is not before:
                self._notify(key, after, now, save=watch)
            else:
                self._store.save_watch(watch)
        self._snapshots.append(NETWORK, "batch", VERIFICATION_SOURCE, now, {"results": recorded})

    def _lone_failure_miss(self, batch, now: datetime) -> None:
        """Spec §8.2: a pool that fails ALONE again after the reference answered in between is not being seen, so it
        counts as a primary miss. A whole-feed outage never does: the reference fails too and stays stale."""
        pools = [key for key in batch.pools if key[1] != self._settings.reference_sol_pool]
        if len(pools) != 1:
            return
        key = pools[0]
        previous = self.scheduler.failure_at(key)
        if previous is None or self._last_reference_at is None or self._last_reference_at <= previous:
            return
        watch = self.scheduler.watch(key)
        before = watch.state
        after = self.verifier.primary(watch, False, now)
        if after is not before:
            self._notify(key, after, now, save=watch)
        else:
            self._store.save_watch(watch)

    def _emit(self, snapshot: PoolSnapshot) -> None:
        self._call(self._on_snapshot, snapshot)

    def _call(self, callback, *args) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except (sqlite3.Error, CallbackFatal):
            raise                                            # storage faults and operator faults stop the feed
        except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
            self.stats["callback_errors"] += 1
            self._logger.warning("event=feed_callback_error error_type=%s", type(error).__name__)

    def _notify(self, key: PoolKey, state: VerifyState, at: datetime, *, save: PoolWatch | None = None) -> None:
        """Raw first: the state change is recorded (replay reads it) before the watch carrying it is saved (`save`)
        and before any callback sees it, so a failed write never leaves a saved state without its row."""
        self._snapshots.append(key[0], key[1], WATCH_STATE_SOURCE, at, {"state": state.value})
        if save is not None:
            self._store.save_watch(save)
        if self._on_verification is None:
            return
        try:
            self._on_verification(key, state, at)
        except (sqlite3.Error, CallbackFatal):
            raise
        except Exception as error:  # noqa: BLE001 - the feed must outlive provider and callback faults
            self.stats["callback_errors"] += 1
            self._logger.warning("event=feed_callback_error error_type=%s", type(error).__name__)
