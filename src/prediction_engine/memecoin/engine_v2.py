"""Paper execution engine v2 (operator v2, Amendment 2): risk-sized entries, SOL accounting, plan-driven exits.

Differences from `engine.MemeEngine` (untouched, kept for the V1 replay and its preregistration):
- The strategy only decides ENTRIES. Its `Enter.usd` and any `Exit` it returns are ignored: size is
  `entry_size_sol`, exits come from the immutable `TradePlan` built on the actual fill.
- Cash is in SOL. Every quote is still computed in USD by `simulator.py` and converted with the SOL/USD rate of
  the snapshot being executed (`sol_usd`); a non-positive rate falls back to the last valid one.
- There is no slot cap: entries are limited by the risk budget, the cash reserve, the liquidity cap and the halt.
- Fills are on the first snapshot of the same pool at or after `decided_at + latency`, like V1.
- Every `Enter` leaves an `EntryDecision` (plan C): `queued` or a stable code, including the three silent drops
  (`position_open`, `buy_pending`, `reentry_cooldown`) that write no trade row.
- A pending sell never expires: it waits for the next observation of its pool (the operator polls open positions
  every ~30 s). Only `mark_dead` and `close_unverified` (spec §8, unseen positions) end a position without one.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .models import ZERO, MemeTrade, PoolSnapshot, usd
from .plan import PlanState, TradePlan, build_plan, evaluate_plan
from .simulator import SimConfig, is_unsellable, quote_buy, quote_sell
from .storage import TradeRepository
from .strategy import Enter, MemeStrategy, OpenPosition

ONE = Decimal(1)
PoolKey = tuple[str, str]
SolUsdSource = Callable[[PoolSnapshot], Decimal]


@dataclass
class _Position:
    position_id: str
    key: PoolKey
    quantity: Decimal
    cost_usd: Decimal
    entry_price_usd: Decimal
    opened_at: datetime
    plan: TradePlan
    state: PlanState
    deposit_sol: Decimal
    exit_pending: bool = False
    stuck: bool = False

    def view(self) -> OpenPosition:
        return OpenPosition(
            position_id=self.position_id, network=self.key[0], pool_address=self.key[1], quantity=self.quantity,
            cost_usd=self.cost_usd, entry_price_usd=self.entry_price_usd, opened_at=self.opened_at,
            exit_pending=self.exit_pending,
        )


@dataclass
class _Pending:
    kind: str                       # "buy" | "sell"
    key: PoolKey
    position_id: str
    decided_at: datetime
    due_at: datetime
    reason: str
    decision_price_usd: Decimal
    usd: Decimal = ZERO             # buy: gross spend at the decision rate (used for rejected rows)
    fraction: Decimal = ONE         # sell: share of the remaining quantity
    level_usd: Decimal | None = None  # sell: protective level the fill must not beat


@dataclass(frozen=True)
class EntryDecision:
    """What the engine did with one `Enter`: `queued` (a buy order waits for its fill) or a rejection code."""

    decided_at: datetime
    pool_address: str
    reason: str
    outcome: str
    position_id: str | None


class MemeEngineV2:
    def __init__(
        self, settings: MemecoinSettings, strategy: MemeStrategy, *, run_id: str, sol_usd: SolUsdSource,
        trades: TradeRepository | None = None,
    ):
        self._settings = settings
        self._strategy = strategy
        self._run_id = run_id
        self._repository = trades
        self._sol_usd = sol_usd
        self._sim = replace(SimConfig.from_settings(settings), rug_rate=usd(settings.operator_rug_rate))
        self._latency = timedelta(seconds=settings.latency_seconds)
        self._capital = usd(settings.capital_sol)
        self._size = usd(settings.entry_size_sol)
        self._fee = usd(settings.network_fee_sol)
        self._deposit = usd(settings.account_deposit_sol)
        self._reserve = usd(settings.cash_reserve_sol)
        self._need = self._size + self._fee + self._deposit
        self.cash_sol = self._capital
        self.locked_sol = ZERO
        self.halted = False
        self.halted_at: datetime | None = None
        self.plans: dict[str, TradePlan] = {}
        self.sol_usd_by_trade: dict[str, Decimal] = {}
        self.trades: list[MemeTrade] = []
        self.decisions: list[EntryDecision] = []
        self._reserved = ZERO
        self._positions: dict[str, _Position] = {}
        self._pending: list[_Pending] = []
        self._last: dict[PoolKey, PoolSnapshot] = {}
        self._last_exit: dict[PoolKey, datetime] = {}
        self._token_key: dict[PoolKey, PoolKey] = {}
        self._last_rate: Decimal | None = None
        self._trade_counter = 0
        self._position_counter = 0

    # ------------------------------------------------------------------ public

    def process(self, snapshot: PoolSnapshot) -> None:
        key = (snapshot.network, snapshot.pool_address)
        self._token_key[key] = (snapshot.network, snapshot.token_address or snapshot.pool_address)
        self._expire_stale_buys(snapshot.received_timestamp)
        self._execute_due(snapshot, key)
        self._last[key] = snapshot
        self._observe_positions(snapshot, key)
        held = [position.view() for position in self._positions.values() if position.key == key]
        for action in self._strategy.on_snapshot(snapshot, held):
            if isinstance(action, Enter):
                self._decide_enter(action, snapshot, key)
        self._check_halt(snapshot.received_timestamp)
        if self._latency == timedelta(0):
            self._execute_due(snapshot, key)

    def drain_decisions(self) -> list[EntryDecision]:
        drained, self.decisions = self.decisions, []
        return drained

    @property
    def positions(self) -> tuple[_Position, ...]:
        """Open positions (stuck ones included). Read only: callers must not mutate them."""
        return tuple(self._positions.values())

    @property
    def last_rate(self) -> Decimal | None:
        return self._last_rate

    def watched_keys(self) -> set[PoolKey]:
        """Pools the feed must poll first: live positions and pending buys (a buy fills on the next observation)."""
        keys = {p.key for p in self._positions.values() if not p.stuck}
        return keys | {o.key for o in self._pending if o.kind == "buy"}

    def mark_dead(self, key: PoolKey, at: datetime, reason: str = "dead_confirmed") -> int:
        """Total loss for every live position in `key` (spec §8.3). Like a rug: no proceeds, the position stays as
        `stuck` (valued at zero, its deposit still locked), its pending sell is cancelled. Returns how many."""
        hit = [p for p in self._positions.values() if p.key == key and not p.stuck]
        for position in hit:
            self._cancel_sells(position)
            position.stuck = True
            self._last_exit[self._token_key.get(key, key)] = at
            self._record(self._trade(
                "sell", "rejected", key, position.position_id, quantity=position.quantity, usd_amount=ZERO,
                reason=reason, decided_at=at, executed_at=at,
            ), self._last_rate)
        if hit:
            self._check_halt(at)
        return len(hit)

    def close_unverified(self, key: PoolKey, at: datetime, surcharge: Decimal, rate: Decimal | None = None) -> int:
        """Spec §8.4: a last simulated sale against the last known snapshot, at its price minus `surcharge`, never
        above what that liquidity allows. The trade reason `unverified_close` marks it as not verified. `rate` is the
        SOL/USD rate in force at `at` (the operator's fresh reference); without one, the last valid rate is used."""
        if rate is not None and rate > 0:
            self._last_rate = rate
        snapshot, rate = self._last.get(key), self._last_rate
        hit = [p for p in self._positions.values() if p.key == key and not p.stuck]
        if snapshot is None or rate is None:
            return 0
        for position in hit:
            self._cancel_sells(position)
            if is_unsellable(key[0], key[1], self._sim):
                position.stuck = True
                self._record(self._trade(
                    "sell", "rejected", key, position.position_id, quantity=position.quantity, usd_amount=ZERO,
                    reason="unsellable", decided_at=at, executed_at=at,
                ), rate)
                continue
            quote = quote_sell(snapshot, position.quantity, self._sim)
            cap = position.quantity * snapshot.price_usd * (ONE - surcharge) * (ONE - self._sim.dex_fee_rate)
            proceeds = min(quote.usd_amount, cap)
            self.cash_sol += proceeds / rate - self._fee + position.deposit_sol
            self.locked_sol -= position.deposit_sol
            del self._positions[position.position_id]
            self._last_exit[self._token_key.get(key, key)] = at
            self._record(self._trade(
                "sell", "filled", key, position.position_id, quantity=position.quantity, usd_amount=proceeds,
                price_usd=proceeds / position.quantity, fee_usd=quote.fee_usd, network_fee_usd=self._fee * rate,
                impact=quote.impact, reason="unverified_close", decided_at=at, executed_at=at,
            ), rate)
        if hit:
            self._check_halt(at)
        return len(hit)

    def _cancel_sells(self, position: _Position) -> None:
        self._pending = [o for o in self._pending if not (o.kind == "sell" and o.position_id == position.position_id)]
        position.exit_pending = False

    def finish(self) -> None:
        for order in self._pending:
            if order.kind == "buy":
                self._reserved -= self._need
                self._record_rejected_buy(order, order.due_at, "session_ended_before_execution", self._last_rate)
            else:
                position = self._positions[order.position_id]
                self._record(self._trade(
                    "sell", "rejected", order.key, order.position_id, quantity=position.quantity, usd_amount=ZERO,
                    reason="session_ended_before_execution", decided_at=order.decided_at, executed_at=order.due_at,
                ), self._last_rate)
        self._pending.clear()
        for position in self._positions.values():
            self._mark(position)

    # ---------------------------------------------------------------- decisions

    def _rate(self, snapshot: PoolSnapshot) -> Decimal | None:
        value = self._sol_usd(snapshot)
        if value > 0:
            self._last_rate = value
        return self._last_rate

    def _decide_enter(self, action: Enter, snapshot: PoolSnapshot, key: PoolKey) -> None:
        now = snapshot.received_timestamp
        silent = self._silent_drop(key, now)
        if silent is not None:
            self.decisions.append(EntryDecision(now, key[1], action.reason, silent, None))
            return
        self._position_counter += 1
        rate = self._rate(snapshot)
        order = _Pending(
            "buy", key, f"p{self._position_counter}", now, now + self._latency, action.reason, snapshot.price_usd,
            usd=self._size * rate if rate else ZERO,
        )
        reason = self._entry_rejection(snapshot, rate)
        self.decisions.append(EntryDecision(now, key[1], action.reason, reason or "queued", order.position_id))
        if reason is not None:
            self._record_rejected_buy(order, now, reason, rate)
            return
        self._reserved += self._need
        self._pending.append(order)

    def _silent_drop(self, key: PoolKey, now: datetime) -> str | None:
        """Drops that write no trade row (so ids and V1-style counts do not move) but still get a code."""
        if any(p.key == key for p in self._positions.values()):
            return "position_open"
        if any(o.key == key and o.kind == "buy" for o in self._pending):
            return "buy_pending"
        last_exit = self._last_exit.get(self._token_key.get(key, key))
        if last_exit is not None and now - last_exit < timedelta(seconds=self._settings.reentry_cooldown_seconds):
            return "reentry_cooldown"
        return None

    def _entry_rejection(self, snapshot: PoolSnapshot, rate: Decimal | None) -> str | None:
        if rate is None:
            return "no_sol_price"
        if self.halted:
            return "halted"
        if self._size * rate > snapshot.liquidity_usd * usd(self._settings.max_size_liquidity_fraction):
            return "size_over_liquidity_cap"
        active = sum(1 for p in self._positions.values() if not p.stuck) + sum(
            1 for o in self._pending if o.kind == "buy"
        )
        risk_per_entry = self._size * usd(self._settings.price_gap_loss_fraction)
        if (active + 1) * risk_per_entry > self._capital * usd(self._settings.max_open_risk_fraction):
            return "risk_budget"
        if self.cash_sol - self._reserved - self._need < self._reserve:
            return "insufficient_cash"
        return None

    # ---------------------------------------------------------------- execution

    def _expire_stale_buys(self, now: datetime) -> None:
        """Expire buys whose pool was never sampled again so they cannot hold cash forever (as V1)."""
        grace = timedelta(seconds=2 * max(self._settings.dense_sample_seconds, self._settings.sparse_sample_seconds))
        for order in [o for o in self._pending if o.kind == "buy" and o.due_at + grace < now]:
            self._pending.remove(order)
            self._reserved -= self._need
            self._record_rejected_buy(order, order.due_at, "no_snapshot_after_latency", self._last_rate)

    def _execute_due(self, snapshot: PoolSnapshot, key: PoolKey) -> None:
        due = [o for o in self._pending if o.key == key and o.due_at <= snapshot.received_timestamp]
        for order in due:
            self._pending.remove(order)
            if order.kind == "buy":
                self._execute_buy(order, snapshot)
            else:
                self._execute_sell(order, snapshot)

    def _execute_buy(self, order: _Pending, snapshot: PoolSnapshot) -> None:
        self._reserved -= self._need
        rate = self._rate(snapshot)
        now = snapshot.received_timestamp
        if rate is None:
            self._record_rejected_buy(order, now, "no_sol_price", rate)
            return
        if self.halted:
            self._record_rejected_buy(order, now, "halted", rate)
            return
        if snapshot.price_usd > order.decision_price_usd * (ONE + usd(self._settings.entry_max_price_deviation)):
            self._record_rejected_buy(order, now, "price_deviation", rate)
            return
        quote = quote_buy(snapshot, self._size * rate, self._sim)
        if not quote.accepted:
            self._record_rejected_buy(order, now, quote.reason or "rejected", rate, impact=quote.impact)
            return
        if self.cash_sol < self._need:
            self._record_rejected_buy(order, now, "insufficient_cash", rate)
            return
        self.cash_sol -= self._need
        self.locked_sol += self._deposit
        plan = build_plan(quote.price_usd, now, self._settings)
        self.plans[order.position_id] = plan
        self._positions[order.position_id] = _Position(
            order.position_id, order.key, quote.quantity, quote.usd_amount, quote.price_usd, now,
            plan, PlanState(peak_price_usd=snapshot.price_usd), self._deposit,
        )
        self._record(self._trade(
            "buy", "filled", order.key, order.position_id, quantity=quote.quantity, usd_amount=quote.usd_amount,
            price_usd=quote.price_usd, fee_usd=quote.fee_usd, network_fee_usd=self._fee * rate,
            impact=quote.impact, reason=order.reason, decided_at=order.decided_at, executed_at=now,
        ), rate)

    def _observe_positions(self, snapshot: PoolSnapshot, key: PoolKey) -> None:
        """Update each held position's peak and queue the exit its plan calls for (filled on the next observation)."""
        now = snapshot.received_timestamp
        for position in self._positions.values():
            if position.key != key or position.exit_pending or position.stuck:
                continue
            position.state.observe(snapshot.price_usd)
            decision = evaluate_plan(position.plan, position.state, snapshot.price_usd, now)
            if decision is None:
                continue
            position.exit_pending = True
            self._pending.append(_Pending(
                "sell", key, position.position_id, now, now + self._latency, decision.kind, snapshot.price_usd,
                fraction=decision.fraction, level_usd=decision.level_usd,
            ))

    def _execute_sell(self, order: _Pending, snapshot: PoolSnapshot) -> None:
        position = self._positions[order.position_id]
        now = snapshot.received_timestamp
        rate = self._rate(snapshot)
        if is_unsellable(order.key[0], order.key[1], self._sim):
            position.stuck = True
            self._record(self._trade(
                "sell", "rejected", order.key, order.position_id, quantity=position.quantity, usd_amount=ZERO,
                reason="unsellable", decided_at=order.decided_at, executed_at=now,
            ), rate)
            return
        quantity = position.quantity * order.fraction
        quote = quote_sell(snapshot, quantity, self._sim)
        proceeds_usd = quote.usd_amount
        if order.level_usd is not None:
            proceeds_usd = min(proceeds_usd, quantity * order.level_usd * (ONE - self._sim.dex_fee_rate))
        self.cash_sol += proceeds_usd / rate - self._fee
        position.quantity -= quantity
        if order.fraction == ONE:
            self.cash_sol += position.deposit_sol
            self.locked_sol -= position.deposit_sol
            del self._positions[order.position_id]
            self._last_exit[self._token_key.get(order.key, order.key)] = now
        else:
            position.state.partial_done = True
            position.exit_pending = False
        self._record(self._trade(
            "sell", "filled", order.key, order.position_id, quantity=quantity, usd_amount=proceeds_usd,
            price_usd=proceeds_usd / quantity, fee_usd=quote.fee_usd, network_fee_usd=self._fee * rate,
            impact=quote.impact, reason=order.reason, decided_at=order.decided_at, executed_at=now,
        ), rate)

    # ------------------------------------------------------------------ marking

    def equity_sol(self) -> Decimal:
        """Cash plus locked deposits plus open positions valued by selling them on their last snapshot.

        A position that `is_unsellable` (the rug draw) is valued at zero from its fill, so the halt sees rugs.
        """
        total = self.cash_sol + self.locked_sol
        rate = self._last_rate  # one global SOL/USD rate; reading it must not mutate state
        if rate is None:
            return total
        for position in self._positions.values():
            if position.stuck or is_unsellable(position.key[0], position.key[1], self._sim):
                continue
            snapshot = self._last[position.key]
            total += quote_sell(snapshot, position.quantity, self._sim).usd_amount / rate - self._fee
        return total

    def _check_halt(self, now: datetime) -> None:
        if not self.halted and self.equity_sol() <= self._capital * (ONE - usd(self._settings.halt_drawdown)):
            self.halted = True
            self.halted_at = now
        if not self.halted:
            return
        for position in self._positions.values():
            if position.exit_pending or position.stuck:
                continue
            position.exit_pending = True
            self._pending.append(_Pending(
                "sell", position.key, position.position_id, now, now + self._latency, "halt_liquidation", ZERO,
            ))

    def _mark(self, position: _Position) -> None:
        snapshot = self._last[position.key]
        rate = self._rate(snapshot)
        if position.stuck or is_unsellable(position.key[0], position.key[1], self._sim):
            self._record(self._trade(
                "mark", "marked", position.key, position.position_id, quantity=position.quantity, usd_amount=ZERO,
                price_usd=ZERO, reason="unsellable_at_end", decided_at=snapshot.received_timestamp,
                executed_at=snapshot.received_timestamp,
            ), rate)
            return
        quote = quote_sell(snapshot, position.quantity, self._sim)
        self._record(self._trade(
            "mark", "marked", position.key, position.position_id, quantity=position.quantity,
            usd_amount=quote.usd_amount, price_usd=quote.price_usd, fee_usd=quote.fee_usd,
            network_fee_usd=self._fee * (rate or ZERO), impact=quote.impact, reason="open_at_end",
            decided_at=snapshot.received_timestamp, executed_at=snapshot.received_timestamp,
        ), rate)

    # ------------------------------------------------------------------ helpers

    def _record_rejected_buy(
        self, order: _Pending, executed_at: datetime, reason: str, rate: Decimal | None, impact: Decimal | None = None,
    ) -> None:
        self._record(self._trade(
            "buy", "rejected", order.key, order.position_id, quantity=ZERO, usd_amount=order.usd, reason=reason,
            impact=impact, decided_at=order.decided_at, executed_at=executed_at,
        ), rate)

    def _trade(self, side: str, status: str, key: PoolKey, position_id: str, **fields) -> MemeTrade:
        self._trade_counter += 1
        return MemeTrade(
            trade_id=f"{self._run_id}-t{self._trade_counter}", position_id=position_id, network=key[0],
            pool_address=key[1], side=side, status=status, **fields,
        )

    def _record(self, trade: MemeTrade, rate: Decimal | None) -> None:
        if rate is not None:
            self.sol_usd_by_trade[trade.trade_id] = rate
        self.trades.append(trade)
        if self._repository is not None:
            self._repository.record(self._run_id, trade)
