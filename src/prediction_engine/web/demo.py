"""Demo sources: replay recorded asset ticks, or generate clearly labelled synthetic data. Nothing here writes.

Both feed a `ReplaySource`, which re-bases timestamps to the present so the UI's freshness logic works, and
labels every message with its mode so the browser can show DEMO or SYNTHETIC.
"""

from __future__ import annotations

import math
import random
import sqlite3
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from .deltas import build_asset_tick
from .messages import Message, Mode, parse_timestamp
from .readers import table_names

SYNTHETIC_START = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
REJECTION_CODES = (
    "insufficient_edge", "excessive_spread", "insufficient_liquidity", "feed_stale", "per_market_limit_exceeded",
)


def recorded_messages(connection: sqlite3.Connection, *, last_rows: int = 2000) -> list[Message]:
    """The last recorded meme snapshots as asset ticks plus one source pulse each, oldest first."""
    if "meme_snapshots" not in table_names(connection):
        return []
    rows = connection.execute(
        "SELECT rowid AS _rowid, * FROM meme_snapshots ORDER BY rowid DESC LIMIT ?", (last_rows,)
    ).fetchall()
    rows.reverse()
    messages: list[Message] = []
    for row in rows:
        try:
            moment = parse_timestamp(row["received_timestamp"])
            data = build_asset_tick(row)
        except (ValueError, KeyError, TypeError):
            continue
        pulse = {"stage": "sources", "table": "meme_snapshots", "row_id": row["_rowid"]}
        messages.append(Message(kind="pipeline_event", ts=moment, source="demo", mode="demo", data=pulse))
        messages.append(Message(kind="asset_tick", ts=moment, source="demo", mode="demo", data=data))
    return messages


def synthetic_messages(*, seed: int = 7, pools: int = 12, steps: int = 240, step_seconds: int = 5) -> list[Message]:
    """A deterministic fake session that exercises every message kind. Every message says `synthetic`."""
    rng = random.Random(seed)
    names = [f"SYN-{index:02d}" for index in range(pools)]
    prices = {name: Decimal(rng.randint(5, 50)) / Decimal(100) for name in names}
    cash = Decimal(100)
    held: dict[str, Decimal] = {}
    out: list[Message] = []
    row_id = 0

    def emit(kind: str, moment: datetime, data: dict[str, Any]) -> None:
        out.append(Message(kind=kind, ts=moment, source="synthetic", mode="synthetic", data=data))

    def pulse(moment: datetime, stage: str) -> None:
        nonlocal row_id
        row_id += 1
        emit("pipeline_event", moment, {"stage": stage, "table": "synthetic", "row_id": row_id})

    for step in range(steps):
        moment = SYNTHETIC_START + timedelta(seconds=step * step_seconds)
        for name in names:
            move = Decimal(rng.randint(-30, 30)) / Decimal(1000)
            prices[name] = max(Decimal("0.0001"), prices[name] * (1 + move)).quantize(Decimal("0.00000001"))
            pulse(moment, "sources")
            emit("asset_tick", moment, {
                "network": "synthetic", "pool_address": name, "name": f"{name} / SOL", "price_usd": str(prices[name]),
                "liquidity_usd": str(20000 + 500 * rng.randint(0, 60)), "fdv_usd": None, "source": "synthetic",
            })
        if step % 12 == 0:
            emit("health", moment, {"scope": "run", "run_id": "synthetic", "status": "running", "stop_reason": None})
        if step % 3 != 0:
            continue
        name = names[rng.randrange(pools)]
        allowed = rng.random() < 0.35
        pulse(moment, "strategy")
        pulse(moment, "risk")
        emit("decision", moment, {
            "run_id": "synthetic", "intent_id": f"syn-{step}", "market_id": name, "allowed": allowed,
            "reason_code": None if allowed else rng.choice(REJECTION_CODES), "tripped_by": None, "blocked_by": None,
            "detail": None, "evaluated_at": moment.isoformat(),
        })
        if not allowed or name in held or cash < 10:
            continue
        quantity = (Decimal(10) / prices[name]).quantize(Decimal("0.00000001"))
        cash -= 10
        held[name] = quantity
        pulse(moment, "execution")
        emit("fill", moment, {
            "run_id": "synthetic", "fill_id": f"syn-fill-{step}", "intent_id": f"syn-{step}", "market_id": name,
            "token_id": name, "filled_at": moment.isoformat(), "quantity": str(quantity), "price": str(prices[name]),
            "fee": "0.05",
        })
        pulse(moment, "ledger")
        emit("position", moment, {
            "run_id": "synthetic", "market_id": name, "token_id": name, "outcome": "YES", "quantity": str(quantity),
            "cost_basis": "10", "realized_pnl": None, "updated_at": moment.isoformat(),
        })
        emit("portfolio", moment, {
            "run_id": "synthetic", "cash": str(cash), "reserved": str(Decimal(10) * len(held)), "eur_per_quote": None,
            "conversion_at": None, "updated_at": moment.isoformat(),
        })
    return out


class ReplaySource:
    """Re-emits a recorded message list at `speed` times real time, looping, with timestamps re-based to now."""

    def __init__(
        self, messages: Sequence[Message], *, speed: float = 10.0, label: Mode = "demo",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC), loop: bool = True,
    ):
        if not math.isfinite(speed) or speed <= 0:
            raise ValueError("speed must be a positive finite number")
        self._messages = sorted(messages, key=lambda message: message.ts)  # stable
        self._speed = speed
        self._label = label
        self._clock = clock
        self._loop = loop
        self._index = 0
        self._started: datetime | None = None
        self._last: datetime | None = None
        self.cycles = 0

    def snapshot(self) -> list[Message]:
        self._started = self._clock()
        self._index = 0
        return []

    def poll(self) -> list[Message]:
        if not self._messages:
            return []
        if self._started is None:
            self._started = self._clock()
        first = self._messages[0].ts
        elapsed = (self._clock() - self._started).total_seconds() * self._speed
        cutoff = first + timedelta(seconds=elapsed)
        out: list[Message] = []
        while self._index < len(self._messages) and self._messages[self._index].ts <= cutoff:
            message = self._messages[self._index]
            moment = self._started + (message.ts - first) / self._speed
            out.append(message.model_copy(update={"ts": moment}))
            self._last = moment
            self._index += 1
        if self._index >= len(self._messages) and self._loop:
            # A cycle lasts at least one real second, so a zero-span source cannot re-emit on every poll.
            span = (self._messages[-1].ts - first).total_seconds() / self._speed
            now = self._clock()
            if (now - self._started).total_seconds() >= max(span, 1.0):
                self._index = 0
                self._started = now
                self.cycles += 1
        return out

    def status(self) -> dict[str, Any]:
        return {
            "source": self._label, "state": "ok" if self._messages else "empty",
            "messages": len(self._messages), "cycles": self.cycles,
            "last_recorded": None if self._last is None else self._last.isoformat(),
        }
