"""Paper execution engine for meme coin snapshots.

Orders decided on a snapshot at time t execute on the first snapshot of the SAME pool received at or
after t + latency (latency 0 executes on the deciding snapshot), priced off that later snapshot.
A pool is entered at most once per run (a filled entry is final; a rejected entry may be retried), so
repeated entries on one pump, each quoted against an independent snapshot, cannot inflate the result.
Cash and the open-position cap are enforced at decision time; pending buys reserve cash. A position
that can never be sold (`is_unsellable`) stays held, is not retried, and is marked at zero at the end.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .models import ZERO, MemeTrade, PoolSnapshot, usd
from .simulator import SimConfig, is_unsellable, quote_buy, quote_sell
from .storage import TradeRepository
from .strategy import Enter, Exit, MemeStrategy, OpenPosition

PoolKey = tuple[str, str]


@dataclass
class _Position:
    position_id: str
    key: PoolKey
    quantity: Decimal
    cost_usd: Decimal
    entry_price_usd: Decimal
    opened_at: datetime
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
    kind: str                  # "buy" | "sell"
    key: PoolKey
    position_id: str
    usd: Decimal               # buy: gross spend
    decided_at: datetime
    due_at: datetime
    reason: str


class MemeEngine:
    def __init__(
        self, settings: MemecoinSettings, strategy: MemeStrategy, *, run_id: str,
        trades: TradeRepository | None = None,
    ):
        self._settings = settings
        self._strategy = strategy
        self._run_id = run_id
        self._repository = trades
        self._sim = SimConfig.from_settings(settings)
        self._latency = timedelta(seconds=settings.latency_seconds)
        self._network_fee = self._sim.network_fee_usd
        self.cash = usd(settings.bankroll_usd)
        self.trades: list[MemeTrade] = []
        self._reserved = ZERO
        self._positions: dict[str, _Position] = {}
        self._entered: set[PoolKey] = set()
        self._pending: list[_Pending] = []
        self._last: dict[PoolKey, PoolSnapshot] = {}
        self._trade_counter = 0
        self._position_counter = 0

    # ------------------------------------------------------------------ public

    def process(self, snapshot: PoolSnapshot) -> None:
        key = (snapshot.network, snapshot.pool_address)
        self._expire_stale(snapshot.received_timestamp)
        self._execute_due(snapshot, key)
        self._last[key] = snapshot
        held = [position.view() for position in self._positions.values() if position.key == key]
        for action in self._strategy.on_snapshot(snapshot, held):
            if isinstance(action, Enter):
                self._decide_enter(action, snapshot, key)
            elif isinstance(action, Exit):
                self._decide_exit(action, snapshot, key)
        if self._latency == timedelta(0):
            self._execute_due(snapshot, key)

    def finish(self) -> None:
        for order in self._pending:
            if order.kind == "buy":
                self._reserved -= order.usd + self._network_fee
                self._record_rejected_buy(order, order.due_at, "session_ended_before_execution")
            else:
                position = self._positions[order.position_id]
                self._record(self._trade(
                    "sell", "rejected", order.key, order.position_id, quantity=position.quantity, usd_amount=ZERO,
                    reason="session_ended_before_execution", decided_at=order.decided_at, executed_at=order.due_at,
                ))
        self._pending.clear()
        for position in self._positions.values():
            self._mark(position)

    # ---------------------------------------------------------------- decisions

    def _decide_enter(self, action: Enter, snapshot: PoolSnapshot, key: PoolKey) -> None:
        if key in self._entered or any(order.key == key and order.kind == "buy" for order in self._pending):
            return
        self._position_counter += 1
        position_id = f"p{self._position_counter}"
        order = _Pending("buy", key, position_id, action.usd, snapshot.received_timestamp,
                         snapshot.received_timestamp + self._latency, action.reason)
        # A stuck (unsellable) position is a realized loss, not exposure: counting it would freeze the strategy
        # and make a higher rug rate look cheaper in the sensitivity table.
        slots = sum(1 for held in self._positions.values() if not held.stuck) + sum(
            1 for pending in self._pending if pending.kind == "buy"
        )
        if slots >= self._settings.max_open_positions:
            self._record_rejected_buy(order, order.decided_at, "max_open_positions")
            return
        need = action.usd + self._network_fee
        if self.cash - self._reserved < need:
            self._record_rejected_buy(order, order.decided_at, "insufficient_cash")
            return
        self._reserved += need
        self._pending.append(order)

    def _decide_exit(self, action: Exit, snapshot: PoolSnapshot, key: PoolKey) -> None:
        position = self._positions.get(action.position_id)
        if position is None or position.key != key or position.exit_pending:
            return
        position.exit_pending = True
        self._pending.append(_Pending(
            "sell", key, position.position_id, ZERO, snapshot.received_timestamp,
            snapshot.received_timestamp + self._latency, action.reason,
        ))

    # ---------------------------------------------------------------- execution

    def _expire_stale(self, now: datetime) -> None:
        """Expire orders whose pool was never sampled again, so they cannot hold a slot and cash forever.

        An order is stale once `due_at` plus twice the slowest sampling interval has passed on the global clock.
        """
        grace = timedelta(seconds=2 * max(self._settings.dense_sample_seconds, self._settings.sparse_sample_seconds))
        for order in [pending for pending in self._pending if pending.due_at + grace < now]:
            self._pending.remove(order)
            if order.kind == "buy":
                self._reserved -= order.usd + self._network_fee
                self._record_rejected_buy(order, order.due_at, "no_snapshot_after_latency")
                continue
            position = self._positions[order.position_id]
            position.exit_pending = False
            self._record(self._trade(
                "sell", "rejected", order.key, order.position_id, quantity=position.quantity, usd_amount=ZERO,
                reason="no_snapshot_after_latency", decided_at=order.decided_at, executed_at=order.due_at,
            ))

    def _execute_due(self, snapshot: PoolSnapshot, key: PoolKey) -> None:
        due = [order for order in self._pending if order.key == key and order.due_at <= snapshot.received_timestamp]
        for order in due:
            self._pending.remove(order)
            if order.kind == "buy":
                self._execute_buy(order, snapshot)
            else:
                self._execute_sell(order, snapshot)

    def _execute_buy(self, order: _Pending, snapshot: PoolSnapshot) -> None:
        need = order.usd + self._network_fee
        self._reserved -= need
        quote = quote_buy(snapshot, order.usd, self._sim)
        if not quote.accepted:
            self._record_rejected_buy(order, snapshot.received_timestamp, quote.reason or "rejected", impact=quote.impact)
            return
        if self.cash < need:
            self._record_rejected_buy(order, snapshot.received_timestamp, "insufficient_cash")
            return
        self.cash -= need
        self._entered.add(order.key)
        self._positions[order.position_id] = _Position(
            order.position_id, order.key, quote.quantity, need, quote.price_usd, snapshot.received_timestamp,
        )
        self._record(self._trade(
            "buy", "filled", order.key, order.position_id, quantity=quote.quantity, usd_amount=quote.usd_amount,
            price_usd=quote.price_usd, fee_usd=quote.fee_usd, network_fee_usd=quote.network_fee_usd,
            impact=quote.impact, decided_at=order.decided_at, executed_at=snapshot.received_timestamp,
        ))

    def _execute_sell(self, order: _Pending, snapshot: PoolSnapshot) -> None:
        position = self._positions[order.position_id]
        if is_unsellable(order.key[0], order.key[1], self._sim):
            position.stuck = True
            self._record(self._trade(
                "sell", "rejected", order.key, order.position_id, quantity=position.quantity, usd_amount=ZERO,
                reason="unsellable", decided_at=order.decided_at, executed_at=snapshot.received_timestamp,
            ))
            return
        quote = quote_sell(snapshot, position.quantity, self._sim)
        self.cash += quote.usd_amount - quote.network_fee_usd
        del self._positions[order.position_id]
        self._record(self._trade(
            "sell", "filled", order.key, order.position_id, quantity=quote.quantity, usd_amount=quote.usd_amount,
            price_usd=quote.price_usd, fee_usd=quote.fee_usd, network_fee_usd=quote.network_fee_usd,
            impact=quote.impact, decided_at=order.decided_at, executed_at=snapshot.received_timestamp,
        ))

    # ------------------------------------------------------------------ marking

    def _mark(self, position: _Position) -> None:
        snapshot = self._last[position.key]
        if position.stuck or is_unsellable(position.key[0], position.key[1], self._sim):
            self._record(self._trade(
                "mark", "marked", position.key, position.position_id, quantity=position.quantity, usd_amount=ZERO,
                price_usd=ZERO, reason="unsellable_at_end", decided_at=snapshot.received_timestamp,
                executed_at=snapshot.received_timestamp,
            ))
            return
        quote = quote_sell(snapshot, position.quantity, self._sim)
        self._record(self._trade(
            "mark", "marked", position.key, position.position_id, quantity=position.quantity,
            usd_amount=quote.usd_amount, price_usd=quote.price_usd, fee_usd=quote.fee_usd,
            network_fee_usd=quote.network_fee_usd, impact=quote.impact, reason="open_at_end",
            decided_at=snapshot.received_timestamp, executed_at=snapshot.received_timestamp,
        ))

    # ------------------------------------------------------------------ helpers

    def _record_rejected_buy(self, order: _Pending, executed_at: datetime, reason: str, impact: Decimal | None = None) -> None:
        self._record(self._trade(
            "buy", "rejected", order.key, order.position_id, quantity=ZERO, usd_amount=order.usd, reason=reason,
            impact=impact, decided_at=order.decided_at, executed_at=executed_at,
        ))

    def _trade(self, side: str, status: str, key: PoolKey, position_id: str, **fields) -> MemeTrade:
        self._trade_counter += 1
        return MemeTrade(
            trade_id=f"{self._run_id}-t{self._trade_counter}", position_id=position_id, network=key[0],
            pool_address=key[1], side=side, status=status, **fields,
        )

    def _record(self, trade: MemeTrade) -> None:
        self.trades.append(trade)
        if self._repository is not None:
            self._repository.record(self._run_id, trade)
