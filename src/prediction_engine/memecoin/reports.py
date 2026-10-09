"""Meme coin run reports. The loss tail is always shown; Sharpe is never computed."""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from prediction_engine.config import MemecoinSettings
from prediction_engine.storage import Database

from .models import ZERO, MemeTrade
from .replay import run_in_memory
from .storage import TradeRepository

MIN_POSITIONS = 30
MIN_DAYS = 3
RUG_LOSS_FRACTION = Decimal("0.9")


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _positions(trades: Sequence[MemeTrade]) -> dict[str, list[MemeTrade]]:
    grouped: dict[str, list[MemeTrade]] = {}
    for trade in trades:
        grouped.setdefault(trade.position_id, []).append(trade)
    return {
        pid: items for pid, items in grouped.items()
        if any(t.side == "buy" and t.status == "filled" for t in items)
    }


def _assumptions(settings: MemecoinSettings) -> list[str]:
    return [
        (
            f"rug/honeypot: {settings.rug_rate} of entries are assumed unsellable "
            f"(hash of seed {settings.seed} and pool id); this is an assumption, not a measurement: "
            "see the sensitivity table"
        ),
        (
            "pool model: constant product with the quote reserve taken as half the snapshot liquidity in USD; "
            "each order is quoted against its own snapshot"
        ),
        (
            f"latency {settings.latency_seconds} s: orders execute on the first later snapshot of the pool; "
            "price moves between snapshots are not simulated"
        ),
        (
            f"costs: DEX fee {settings.dex_fee_rate}, network fee {settings.network_fee_usd} USD per transaction, "
            f"entry slippage tolerance {settings.max_slippage}; exits are never rejected for slippage"
        ),
        "exit rules use the snapshot spot price; sizes are USD, with no EUR conversion",
        "open positions are marked at their last snapshot as if sold with price impact",
        (
            f"collection coverage: a pool is sampled again only if it had at least {settings.track_min_liquidity_usd:g} "
            "USD of liquidity when discovered; pools that launch thin and grow are absent from every replay"
        ),
    ]


def summarize_trades(trades: Sequence[MemeTrade], settings: MemecoinSettings) -> dict:
    positions = _positions(trades)
    pnls: dict[str, Decimal] = {}
    classes = Counter()
    rug_like = 0
    for pid, items in positions.items():
        cost = sum((-t.cash_effect for t in items if t.side == "buy" and t.status == "filled"), ZERO)
        pnl = sum((t.cash_effect for t in items if t.status in ("filled", "marked")), ZERO)
        pnls[pid] = pnl
        if any(t.side == "sell" and t.status == "filled" for t in items):
            classes["closed"] += 1
        elif any(t.side == "mark" and t.reason == "unsellable_at_end" for t in items):
            classes["stuck"] += 1
            rug_like += 1
            continue
        else:
            classes["open_marked"] += 1
        if cost > 0 and pnl <= -RUG_LOSS_FRACTION * cost:
            rug_like += 1
    values = sorted(pnls.values())
    count = len(values)
    live = [t for t in trades if t.status in ("filled", "marked")]
    days = {t.executed_at.date().isoformat() for t in trades}
    caveats = []
    if count < MIN_POSITIONS:
        caveats.append(f"sample: only {count} positions (< {MIN_POSITIONS}); no performance conclusion is supported")
    if len(days) < MIN_DAYS:
        caveats.append(f"sample: trades cover {len(days)} UTC day(s) (< {MIN_DAYS}); regime effects are untested")
    caveats.append("sharpe/annualized return not reported: the sample is too short and the loss tail is heavy")
    return {
        "positions": {
            "opened": count, "closed": classes["closed"], "open_marked": classes["open_marked"], "stuck": classes["stuck"],
        },
        "pnl": {
            "total": str(sum(values, ZERO)),
            "mean": _text(statistics.mean(values)) if values else None,
            "median": _text(statistics.median(values)) if values else None,
            "p10": _text(values[int(0.1 * (count - 1))]) if values else None,
            "best": _text(values[-1]) if values else None,
            "worst": _text(values[0]) if values else None,
            "win_rate": _text(Decimal(sum(1 for v in values if v > 0)) / Decimal(count)) if values else None,
            "worst_five": [str(v) for v in values[:5]],
        },
        "costs": {
            "dex_fees": str(sum((t.fee_usd for t in live), ZERO)),
            "network_fees": str(sum((t.network_fee_usd for t in live), ZERO)),
        },
        "rejections": dict(sorted(Counter(t.reason for t in trades if t.status == "rejected").items())),
        "rug_like": rug_like,
        "caveats": caveats,
        "assumptions": _assumptions(settings),
    }


def build_meme_report(database: Database, run_id: str, settings: MemecoinSettings) -> dict:
    run = database.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if run is None:
        raise KeyError(f"unknown run: {run_id}")
    report = summarize_trades(TradeRepository(database).list(run_id), settings)
    return {
        "run_id": run_id, "strategy": run["strategy"], "status": run["status"], "stop_reason": run["stop_reason"],
        "started_at": run["started_at"], "ended_at": run["ended_at"], **report,
    }


def rug_sensitivity(
    settings: MemecoinSettings, strategy_name: str, source: Database, start: datetime, end: datetime,
    rates: Sequence[float],
) -> list[dict]:
    """Re-run the same recording under each rug rate; rows keep the requested order, none is picked as best."""
    rows = []
    for rate in rates:
        trades = run_in_memory(settings.model_copy(update={"rug_rate": rate}), strategy_name, source, start, end)
        summary = summarize_trades(trades, settings.model_copy(update={"rug_rate": rate}))
        rows.append({
            "rug_rate": rate, "positions": summary["positions"]["opened"], "stuck": summary["positions"]["stuck"],
            "total_pnl": summary["pnl"]["total"], "worst": summary["pnl"]["worst"], "rejections": summary["rejections"],
        })
    return rows
