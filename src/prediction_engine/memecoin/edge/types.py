"""Shared value types of the offline position evaluator (plan D, resolution R15).

Pure data: no clock, no I/O. `position.py` and `unseen.py` import these; nothing here depends on them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from ...config import MemecoinSettings
from ..simulator import SimConfig


@dataclass(frozen=True)
class UnseenPolicy:
    gap_slots: int = 288
    mode: Literal["surcharge", "total_loss"] = "surcharge"
    surcharge: Decimal = Decimal("0.30")
    healthy_min_entry_fraction: Decimal = Decimal("0.5")
    healthy_min_liquidity_usd: Decimal = Decimal(50000)     # = universe_min_liquidity_usd
    healthy_max_sell_impact: Decimal = Decimal("0.15")


@dataclass(frozen=True)
class EvalParams:
    """Everything the evaluator replicates from the engine, copied from MemecoinSettings (no clock, no global config)."""

    settings: MemecoinSettings                    # passed as is to build_plan
    sim: SimConfig                                # SimConfig.from_settings(settings) with rug_rate replaced (rug is composed apart)
    rug_mode: Literal["entry", "pool"]
    unseen: UnseenPolicy
    end_at: datetime                              # end of the data range (right censoring of the series)


class PositionStatus(StrEnum):
    CLOSED = "closed"                 # full exit (any plan reason, closed gap or total loss for unseen)
    REJECTED = "rejected"             # no entry: see reject_reason
    OPEN_AT_END = "open_at_end"       # the range ended with the position open (censored / unseen per policy)


@dataclass(frozen=True)
class LegResult:
    side: Literal["buy", "sell"]
    reason: str                       # "breakout_24h"|"dip_reversion" on the buy; PlanExit.kind or "unverified_close"/"unverified_loss" on a sell
    slot: int
    at: datetime
    quantity: Decimal
    usd_net: Decimal                  # buy: quote.usd_amount (gross spend); sell: proceeds after the cap (net of fee)
    sol_usd: Decimal                  # applied rate (with fallback)
    fee_usd: Decimal                  # quote.fee_usd (uncapped)
    fee_sol: Decimal                  # fee_usd / sol_usd
    network_sol: Decimal              # network_fee_sol
    impact_sol: Decimal               # derived impact cost (R5)


@dataclass(frozen=True)
class PositionResult:
    status: PositionStatus
    reject_reason: str | None         # price_deviation|slippage|no_liquidity|size_over_liquidity_cap|no_sol_price|no_snapshot_after_latency|no_entry|None
    reasons: tuple[str, ...]          # chain of reasons: ("partial", "trailing_stop") ...
    entry_slot: int | None
    entry_at: datetime | None
    entry_price_usd: Decimal | None   # quote price (net of fee), the plan's
    exit_at: datetime | None
    size_sol: Decimal                 # entry_size_sol
    pnl_sol: Decimal | None           # NO-rug path: sum(sells usd_net / sol_usd - n_sells*network) - size - network [+ deposit on a normal close]
    ret: Decimal | None               # pnl_sol / size_sol
    ret_if_rugged: Decimal            # -(size + network + deposit) / size (constant; the assumed risk is composed by stats.expected_return)
    cost_fee_sol: Decimal             # sum(fee_sol) over all legs (for the x1.5 cost)
    cost_network_sol: Decimal         # sum(network_sol)
    cost_impact_sol: Decimal          # sum(impact_sol)
    flags: frozenset[str]             # {"rate_fallback","stop_gap","capped_stop","partial","unseen_gap","unseen_total_loss","unseen_surcharge","end_of_range","first_row_only"}
    legs: tuple[LegResult, ...]
