"""Operator v2 (plan C): one engine v2 portfolio per strategy, fed by the feed live or by recorded rows in replay.

The operator is a pure function of its event stream (snapshots and verification-state changes, in arrival order):
every clock it reads is an event time, so the live run, a replay of its rows and a restart give the same trades.
- Each strategy has its own `MemeEngineV2` with `capital_sol` (0.2 SOL); the halt (20 %) lives in the engine.
- Each fired signal is stored with the engine's decision (`queued` or a stable code); a queued buy is resolved later
  by its trade (`filled` or the execution rejection code).
- Unseen positions (spec §8): `dead_confirmed` is a total loss; `missing`, `verifying` and `indeterminate` cost
  nothing; a position still unseen `unverified_close_seconds` after verification began is sold at its last snapshot
  minus `unverified_surcharge` (reason `unverified_close`) if that pool was healthy, written off otherwise, and only
  while the SOL reference is fresh (a whole-feed outage never closes anything). Deadlines are checked at the end of a
  batch and on a state change, never between two pools of the same batch.
- `no_trade` must stay at exactly `capital_sol`: any change is an accounting fault and stops the operator.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .engine_v2 import MemeEngineV2
from .feed import CallbackFatal
from .models import PoolSnapshot, usd
from .operator_storage import OperatorStore, PositionRow
from .strategies import V2_STRATEGY_NAMES, build_strategy_v2
from .strategies_v2 import UniverseSource, V2Strategy
from .verification import VerifyState
from .watch import PoolKey, SolUsdTracker

QUIET = (VerifyState.SEEN, VerifyState.MISSING)       # no verification running


class OperatorFault(RuntimeError):
    """An invariant broke (accounting, signal/decision pairing). The operator stops instead of guessing."""


class Operator:
    def __init__(self, settings: MemecoinSettings, store: OperatorStore, *, run_id: str, sol_usd: SolUsdTracker,
                 universe: UniverseSource, strategies: Mapping[str, V2Strategy] | None = None,
                 clock: Callable[[], datetime] | None = None):
        self._settings, self._store, self.run_id = settings, store, run_id
        self.sol_usd = sol_usd
        self._clock = clock
        if strategies is None:
            strategies = {name: build_strategy_v2(name, settings, universe=universe, sol_usd=sol_usd)
                          for name in V2_STRATEGY_NAMES}
        self.strategies = dict(strategies)
        self.engines = {name: MemeEngineV2(settings, strategy, run_id=f"{run_id}-{name}", sol_usd=sol_usd)
                        for name, strategy in self.strategies.items()}
        self._capital = usd(settings.capital_sol)
        self._surcharge = usd(settings.unverified_surcharge)
        self._dead_liquidity = usd(settings.dead_liquidity_usd)
        self._verify: dict[PoolKey, tuple[VerifyState, datetime | None]] = {}
        self._liquidity: dict[PoolKey, Decimal] = {}
        self._queued: set[tuple[str, str]] = set()
        self._written = dict.fromkeys(self.engines, 0)
        self.last_event_at: datetime | None = None

    # ------------------------------------------------------------------ inputs

    def prime(self, snapshots: Iterable[PoolSnapshot]) -> None:
        """History before the run (from `preload_start`): fills the strategies' slot grids, never decides."""
        history = list(snapshots)
        for strategy in self.strategies.values():
            prime = getattr(strategy, "prime", None)
            if prime is not None:
                prime(history)

    def on_snapshot(self, snapshot: PoolSnapshot, *, write_state: bool = True) -> None:
        at = snapshot.received_timestamp
        key = (snapshot.network, snapshot.pool_address)
        with self._store.transaction():
            self._verify.pop(key, None)                  # seen again: verification is over for this pool
            self._liquidity[key] = snapshot.liquidity_usd
            for name, engine in self.engines.items():
                engine.process(snapshot)
                self._record_signals(name, engine)
            self._after(at, write_state)

    def on_batch_end(self, at: datetime, *, write_state: bool = True) -> None:
        """Every pool of the batch has been processed: only now can a deadline tell a pool that is gone from one that
        simply comes later in the batch (after an outage the reference, first in the batch, is fresh again)."""
        with self._store.transaction():
            self._deadlines(at)
            self._after(at, write_state)

    def on_verification(self, key: PoolKey, state: VerifyState, at: datetime, *, write_state: bool = True) -> None:
        with self._store.transaction():
            self._deadlines(at)
            if state is VerifyState.DEAD_CONFIRMED:
                self._verify.pop(key, None)
                for engine in self.engines.values():
                    engine.mark_dead(key, at)
            elif state in QUIET:
                self._verify[key] = (state, None)
            else:
                previous = self._verify.get(key)
                since = previous[1] if previous is not None and previous[1] is not None else at
                self._verify[key] = (state, since)
            self._after(at, write_state)

    def open_positions(self) -> set[PoolKey]:
        """Tier 0 for the feed: every live position and every pending buy of every portfolio."""
        keys: set[PoolKey] = set()
        for engine in self.engines.values():
            keys |= engine.watched_keys()
        return keys

    def feed_callbacks(self) -> tuple[Callable, Callable, Callable]:
        """Callbacks for `Feed`: any operator error stops the feed (`CallbackFatal`) instead of being skipped, so the
        live run can never silently drift away from its replay."""
        def on_snapshot(snapshot: PoolSnapshot) -> None:
            self._guard(self.on_snapshot, snapshot)

        def on_verification(key: PoolKey, state: VerifyState, at: datetime) -> None:
            self._guard(self.on_verification, key, state, at)

        def on_batch_end(at: datetime) -> None:
            self._guard(self.on_batch_end, at)

        return on_snapshot, on_verification, on_batch_end

    @staticmethod
    def _guard(function, *args) -> None:
        try:
            function(*args)
        except (sqlite3.Error, CallbackFatal):
            raise
        except Exception as error:
            raise CallbackFatal(f"{type(error).__name__}: {error}") from error

    # --------------------------------------------------------------- internals

    def _deadlines(self, at: datetime) -> None:
        """Spec §8.4, driven by event time only (at a batch end or a state change, never in the middle of a batch).
        Closes nothing while the SOL reference is stale (feed outage); a sale converts at the rate in force at `at`."""
        limit = self._settings.unverified_close_seconds
        due = [key for key, (state, since) in self._verify.items()
               if state not in QUIET and since is not None and (at - since).total_seconds() >= limit]
        rate = self.sol_usd.at(at)
        if not due or rate <= 0:
            return
        for key in sorted(due):
            healthy = self._liquidity.get(key, Decimal(0)) >= self._dead_liquidity
            for engine in self.engines.values():
                if healthy:
                    engine.close_unverified(key, at, self._surcharge, rate)
                else:
                    engine.mark_dead(key, at, "unverified_unhealthy")
            if not any(position.key == key and not position.stuck
                       for engine in self.engines.values() for position in engine.positions):
                del self._verify[key]                    # a position that could not be closed stays due

    def _record_signals(self, name: str, engine: MemeEngineV2) -> None:
        drain = getattr(self.strategies[name], "drain_signals", None)
        records = drain() if drain is not None else []
        decisions = engine.drain_decisions()
        if drain is not None and len(records) != len(decisions):
            raise OperatorFault(f"{name}: {len(records)} signals but {len(decisions)} engine decisions")
        for record, decision in zip(records, decisions, strict=False):
            self._store.record_signal(self.run_id, record, decision.outcome, decision.position_id)
            if decision.outcome == "queued":
                self._queued.add((name, decision.position_id))

    def _after(self, at: datetime, write_state: bool) -> None:
        self.last_event_at = at
        for name, engine in self.engines.items():
            for trade in engine.trades[self._written[name]:]:
                plan = engine.plans.get(trade.position_id) if trade.side == "buy" and trade.status == "filled" else None
                self._store.record_trade(self.run_id, name, trade, engine.sol_usd_by_trade.get(trade.trade_id), plan)
                if trade.side == "buy" and (name, trade.position_id) in self._queued:
                    self._queued.discard((name, trade.position_id))
                    outcome = "filled" if trade.status == "filled" else trade.reason or "rejected"
                    self._store.resolve_signal(self.run_id, name, trade.position_id, outcome, trade.trade_id,
                                               trade.executed_at)
            self._written[name] = len(engine.trades)
        no_trade = self.engines.get("no_trade")
        if no_trade is not None and (no_trade.trades or no_trade.cash_sol != self._capital):
            raise OperatorFault("the no_trade portfolio moved: accounting fault, evaluation stops")
        if write_state:
            self.write_state(at)

    def flush(self) -> None:
        """Write the current state once (replay and resume write it at the end instead of after every event)."""
        if self.last_event_at is not None:
            with self._store.transaction():
                self.write_state(self.last_event_at)

    def write_state(self, at: datetime) -> None:
        """Current portfolios and open positions (what reports and the web read) plus the heartbeat."""
        for name, engine in self.engines.items():
            rows = []
            for position in engine.positions:
                state, since = self._verify.get(position.key, (VerifyState.SEEN, None))
                rows.append(PositionRow(position.position_id, position.key[0], position.key[1], position.opened_at,
                                        position.quantity, position.entry_price_usd, position.exit_pending,
                                        position.stuck, state.value, since))
            self._store.save_portfolio(self.run_id, name, capital_sol=self._capital, cash_sol=engine.cash_sol,
                                       locked_sol=engine.locked_sol, equity_sol=engine.equity_sol(),
                                       halted=engine.halted, halted_at=engine.halted_at, positions=rows,
                                       updated_at=at)
        self._store.heartbeat(self.run_id, self._clock() if self._clock is not None else at, last_event_at=at)
