"""Pure state machine for pools the primary feed stopped seeing (spec §8). No clock, no network: callers pass `now`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from prediction_engine.config import MemecoinSettings

from .secondary import SecondaryResult, SecondaryStatus


class VerifyState(StrEnum):
    SEEN = "seen"
    MISSING = "missing"
    VERIFYING = "verifying"
    DEAD_CONFIRMED = "dead_confirmed"
    INDETERMINATE = "indeterminate"


@dataclass
class PoolWatch:
    network: str
    pool_address: str
    mint: str | None = None
    last_attempt: datetime | None = None
    last_seen: datetime | None = None
    consecutive_misses: int = 0
    state: VerifyState = VerifyState.SEEN
    verify_started: datetime | None = None
    dead_since: datetime | None = None
    last_secondary: datetime | None = None
    last_secondary_status: SecondaryStatus | None = None
    secondary_checks: int = 0


class Verifier:
    def __init__(self, settings: MemecoinSettings):
        self._threshold = settings.miss_threshold
        self._window = timedelta(seconds=settings.verification_window_seconds)
        self._backoff = timedelta(seconds=settings.verification_backoff_seconds)

    def primary(self, watch: PoolWatch, seen: bool, now: datetime) -> VerifyState:
        if seen:
            watch.last_seen = now
            watch.consecutive_misses = 0
            watch.state = VerifyState.SEEN
            watch.verify_started = watch.dead_since = watch.last_secondary = watch.last_secondary_status = None
            watch.secondary_checks = 0
            return watch.state
        watch.consecutive_misses += 1
        if watch.consecutive_misses >= self._threshold:
            if watch.verify_started is None:
                watch.verify_started = now
            if watch.state in (VerifyState.SEEN, VerifyState.MISSING):
                watch.state = VerifyState.VERIFYING
        elif watch.state is VerifyState.SEEN:
            watch.state = VerifyState.MISSING
        return watch.state

    def secondary(self, watch: PoolWatch, result: SecondaryResult, now: datetime) -> VerifyState:
        if watch.state in (VerifyState.SEEN, VerifyState.MISSING):
            return watch.state                                   # nothing to verify yet
        watch.last_secondary, watch.last_secondary_status = now, result.status
        watch.secondary_checks += 1
        if result.status is SecondaryStatus.ALIVE:
            watch.dead_since = None
            watch.state = VerifyState.VERIFYING
        elif result.status is SecondaryStatus.DEAD:
            if watch.dead_since is None:
                watch.dead_since = now
            watch.state = (
                VerifyState.DEAD_CONFIRMED if now - watch.dead_since >= self._window else VerifyState.VERIFYING
            )
        else:
            started = watch.verify_started or now
            watch.state = VerifyState.INDETERMINATE if now - started >= self._window else VerifyState.VERIFYING
        return watch.state

    def secondary_due(self, watch: PoolWatch, now: datetime) -> bool:
        if watch.state not in (VerifyState.VERIFYING, VerifyState.INDETERMINATE):
            return False
        if watch.last_secondary is None:
            return True
        return now - watch.last_secondary >= self._backoff * 2 ** min(watch.secondary_checks, 4)
