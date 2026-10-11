"""Request budget, watch scheduling (open positions first) and the recorded SOL/USD reference."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .http import AnyJsonHttp, RateLimitedError
from .models import PoolSnapshot
from .verification import PoolWatch

PoolKey = tuple[str, str]
BATCH_CAPACITY = 29                      # 30 pairs per DexScreener call, one slot is the SOL/USDC reference pair
WSOL = "So11111111111111111111111111111111111111112"
SOL_PRICE_BAND = (Decimal(1), Decimal(100000))      # USD; outside this a "SOL price" is a provider fault, not a rate


class RateBudget:
    """Minimum spacing between primary-source calls plus a cooldown after a 429."""

    def __init__(self, per_minute: float, cooldown_seconds: float):
        self._spacing = timedelta(seconds=60.0 / per_minute)
        self._cooldown = timedelta(seconds=cooldown_seconds)
        self._next_allowed: datetime | None = None

    def wait_seconds(self, now: datetime) -> float:
        if self._next_allowed is None:
            return 0.0
        return max(0.0, (self._next_allowed - now).total_seconds())

    def _extend(self, until: datetime) -> None:
        self._next_allowed = until if self._next_allowed is None else max(self._next_allowed, until)

    def record(self, now: datetime) -> None:
        self._extend(now + self._spacing)               # never shortens a longer pending wait (e.g. a 429 cooldown)

    def penalize(self, now: datetime) -> None:
        self._extend(now + self._cooldown)


class RateGate:
    """Wraps the real client: stamps every call into the budget and turns a 429 into the cooldown. Never sleeps."""

    def __init__(self, http: AnyJsonHttp, budget: RateBudget, clock: Callable[[], datetime]):
        self._http, self._budget, self._clock = http, budget, clock

    async def get_any(self, url: str, *, headers: dict[str, str] | None = None) -> object:
        self._budget.record(self._clock())
        try:
            return await self._http.get_any(url, headers=headers)
        except RateLimitedError:
            self._budget.penalize(self._clock())
            raise


@dataclass(frozen=True)
class _Failure:
    at: datetime
    streak: int
    group: int


@dataclass(frozen=True)
class Batch:
    pools: tuple[PoolKey, ...]
    has_open: bool


class WatchScheduler:
    def __init__(self, settings: MemecoinSettings):
        self._open_interval = timedelta(seconds=settings.position_poll_seconds)
        self._sweep_interval = timedelta(seconds=settings.sweep_interval_seconds)
        self._failure_cooldown = timedelta(seconds=settings.failure_cooldown_seconds)
        self._universe: set[PoolKey] = set()
        self._watches: dict[PoolKey, PoolWatch] = {}
        self._failures: dict[PoolKey, _Failure] = {}              # in memory only: a restart forgets them

    def set_universe(self, pools: set[PoolKey]) -> None:
        self._universe = set(pools)

    def restore(self, watches: dict[PoolKey, PoolWatch]) -> None:
        self._watches.update(watches)

    def watch(self, key: PoolKey) -> PoolWatch:
        if key not in self._watches:
            self._watches[key] = PoolWatch(network=key[0], pool_address=key[1])
        return self._watches[key]

    def watches(self, keys) -> list[PoolWatch]:
        """The existing watches for exactly these keys; creates none."""
        return [self._watches[key] for key in keys if key in self._watches]

    def next_batch(self, now: datetime, open_pools: set[PoolKey]) -> Batch | None:
        """Everything due, open positions first (they are polled faster), oldest attempt first, at most 29 pools.

        Pools whose last batch failed are ordered behind the others, and a failed group is retried in halves so one
        bad pool cannot keep its neighbours from ever being answered: a batch only holds pools with the same failure
        streak, and a pool that failed in a batch of n is retried in a batch of at most n // 2.
        """
        due: list[tuple[int, int, int, datetime, PoolKey]] = []
        for key in open_pools | self._universe:
            interval = self._open_interval if key in open_pools else self._sweep_interval
            last = self.watch(key).last_attempt
            if last is None or now - last >= interval:
                failure = self._failures.get(key)
                recent = int(failure is not None and now - failure.at < self._failure_cooldown)
                if recent and failure.group == 1:
                    continue                          # alone and still failing (open or not): wait the cooldown so the
                                                      # sweep and the SOL reference run in between (plan C)
                due.append((0 if key in open_pools else 1, recent, failure.streak if failure else 0,
                            last or datetime.min.replace(tzinfo=now.tzinfo), key))
        if not due:
            return None
        due.sort()
        leader = self._failures.get(due[0][4])
        streak = leader.streak if leader else 0
        limit = BATCH_CAPACITY if leader is None else max(1, leader.group // 2)
        chosen = [entry for entry in due if entry[2] == streak][:limit]
        return Batch(tuple(entry[4] for entry in chosen), any(entry[0] == 0 for entry in chosen))

    def mark_attempt(self, keys, now: datetime) -> None:
        for key in keys:
            self.watch(key).last_attempt = now
            self._failures.pop(key, None)

    def failure_at(self, key: PoolKey) -> datetime | None:
        failure = self._failures.get(key)
        return None if failure is None else failure.at

    def mark_failure(self, keys, now: datetime) -> None:
        """A provider error (not a 429) on a batch: no miss and no attempt mark, but retry these pools later and smaller."""
        keys = list(keys)
        for key in keys:
            previous = self._failures.get(key)
            self._failures[key] = _Failure(now, (previous.streak if previous else 0) + 1, len(keys))


class SolUsdTracker:
    """`sol_usd(snapshot)` for engine v2: the recorded SOL/USDC reference price, never newer than the snapshot."""

    def __init__(self, max_age: timedelta, keep: int = 2000):
        self._max_age, self._keep = max_age, keep
        self._times: list[datetime] = []
        self._prices: list[Decimal] = []

    @staticmethod
    def plausible(price: Decimal) -> bool:
        return SOL_PRICE_BAND[0] <= price <= SOL_PRICE_BAND[1]

    def update(self, snapshot: PoolSnapshot) -> bool:
        """True when the price was recorded; False when it was ignored (foreign pair, straggler or implausible)."""
        if snapshot.token_address != WSOL:
            return False                                        # an inverted or foreign pair must never set the rate
        if not self.plausible(snapshot.price_usd):
            return False
        if self._times and snapshot.received_timestamp < self._times[-1]:
            return False                                        # references arrive in order; ignore stragglers
        self._times.append(snapshot.received_timestamp)
        self._prices.append(snapshot.price_usd)
        if len(self._times) > self._keep:
            del self._times[:-self._keep], self._prices[:-self._keep]
        return True

    def __call__(self, snapshot: PoolSnapshot) -> Decimal:
        return self.at(snapshot.received_timestamp)

    def at(self, moment: datetime) -> Decimal:
        """The rate in force at `moment`; 0 when none is recorded or the last one is older than `max_age`."""
        index = bisect_right(self._times, moment) - 1
        if index < 0 or moment - self._times[index] > self._max_age:
            return Decimal(0)
        return self._prices[index]
