# Operator v2, Plan A: Engine v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `MemeEngineV2`: a paper execution engine for consolidated Solana tokens with an immutable per-position trade plan (stop, partial sale, trailing, cap, max hold), risk-sized entries, SOL accounting and an automatic 20 % drawdown halt.

**Architecture:** Two new modules beside the untouched V1 engine: `memecoin/plan.py` (frozen `TradePlan` plus pure exit rules) and `memecoin/engine_v2.py` (`MemeEngineV2`, same snapshot-in / trades-out contract as `MemeEngine`, reusing `simulator.py` quotes). Strategies only decide entries; the engine owns size and exits. New settings live in `MemecoinSettings` with Amendment 2 defaults. Persistence (migration v8), the operator loop, the feed and the strategies for this universe are other plans (B, C, A2).

**Tech Stack:** Python 3.12, Pydantic v2 (`MemecoinSettings`), `decimal.Decimal`, pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-10-11-live-paper-operator-v2-design.md` (sections 4.3, 6, 7, 9) and `docs/research/council/2026-10-11-decision-record.md` (Enmienda 2: E5, E6). Council reports: `2026-10-11-consolidated-plan-capital.md`.

## Global Constraints

- Paper only: no live mode, wallets, keys or order signing.
- Money and quantities are `Decimal`; config floats become Decimals through `models.usd(...)` (`Decimal(str(x))`). Timestamps are tz-aware UTC.
- The V1 engine (`engine.py`), `strategy.py`, `strategies.py`, `replay.py` and their tests must not change behaviour (suite stays green: 695 tests at start; `ruff check src tests` keeps only its 3 pre-existing warnings: `config.py` I001, `database.py` I001 and UP037).
- Starting values (fixed a priori, never swept): stop −10 %, partial 50 % at +15 %, trailing 10 % from the observed peak, stop to break-even after the partial, cap +50 %, max hold 24 h (48 h after the partial), re-entry cooldown 24 h, entry price deviation cap 5 %, capital 0.2 SOL, entry size 0.025 SOL, cash reserve 0.08 SOL, open-risk ≤ 50 % of capital with price risk counted as 50 % of each entry, size ≤ 1 % of pool liquidity, halt at 20 % drawdown, network fee 0.0002 SOL per swap, token-account deposit 0.00149 SOL (locked, returned on full close).
- A fill is on the first snapshot of the same pool at or after `decided_at + latency_seconds`. A protective sell (stop, trailing, break-even) never fills better than its level, counting the DEX fee (net proceeds ≤ `quantity * level * (1 - dex_fee_rate)`); an objective sell (partial, cap) has no floor.
- Code, comments and commit messages in English. Commit messages end with: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- Do not `git push`. Do not touch `docs/research/wallet-candidates-2026-10-10.md` or `strategies_user/Post_X.md` (user's files); stage only the files each task names.

## Rulings made while planning (spec was silent)

- R0: engine v2 builds its `SimConfig` from `operator_rug_rate` (0.02), never from V1's `rug_rate` (0.10); nothing in run config is needed to get the agreed value.
- R1: the risk budget counts each open or pending entry as `entry_size_sol * price_gap_loss_fraction` (0.5) against `capital_sol * max_open_risk_fraction`; the rug is not in the budget, it is drawn by `is_unsellable` (V1 mechanism) with `operator_rug_rate`.
- R2: a position that `is_unsellable` is valued at zero in equity from its fill (V1 marks it zero at the end; v2 must see it for the halt).
- R3: SOL/USD comes from an injected `sol_usd(snapshot) -> Decimal`; a non-positive value falls back to the last valid rate; if none exists yet the buy is rejected `no_sol_price`. Where the real rate comes from is plan B/C.
- R4: pending sells never expire in v2 (unseen-position handling is the operator's, plan C); pending buys expire as in V1.
- R6 (for plan B): the re-entry cooldown is keyed by pool here; the spec says per token. Plan B must either fix one pool per token for the whole run or give snapshots a token key, otherwise re-entry through another pool bypasses the cooldown.
- R5: the strategy's `Enter.usd` and any `Exit` it returns are ignored by v2.

## Review Focus

- Gap through the stop (price jumps from above the stop to far below): fills at the observed (worse) price, never at the stop level. Pinned in Task 4.
- Recovery between decision and fill for a protective sell: proceeds capped at the level. Pinned in Task 4.
- Stop and target both reachable in one snapshot: not possible for one price; partial vs cap order is tested in Task 2.
- Strategy re-entering the same pool right after an exit: blocked for 24 h silently, allowed after. Pinned in Task 4.
- A pool that is unsellable (rug draw) must trigger the halt and block later entries without crashing. Pinned in Task 5.
- Non-positive SOL/USD rate: no crash, no free money. Pinned in Task 3.

## File Structure

- Modify `src/prediction_engine/config.py` (`MemecoinSettings`): new fields and validators.
- Modify `config/example.toml`: document the new keys.
- Create `src/prediction_engine/memecoin/plan.py`: `TradePlan`, `PlanState`, `PlanExit`, `build_plan`, `evaluate_plan`.
- Create `src/prediction_engine/memecoin/engine_v2.py`: `MemeEngineV2`.
- Create `tests/test_memecoin_plan_config.py`, `tests/test_memecoin_plan.py`, `tests/test_memecoin_engine_v2.py`.
- Modify `docs/ROADMAP.md` (plan A status) in the last task.

---

### Task 1: v2 settings

**Files:**
- Modify: `src/prediction_engine/config.py` (inside `class MemecoinSettings`, after `min_enter_probability`; extend `validate_consistency`)
- Modify: `config/example.toml` (end of the `[memecoin]` section)
- Test: `tests/test_memecoin_plan_config.py`

**Interfaces:**
- Produces (all on `MemecoinSettings`): `plan_stop_pct`, `plan_partial_at_pct`, `plan_partial_fraction`, `plan_trailing_pct`, `plan_cap_pct`, `plan_max_hold_seconds`, `plan_max_hold_after_partial_seconds`, `reentry_cooldown_seconds`, `entry_max_price_deviation`, `capital_sol`, `entry_size_sol`, `cash_reserve_sol`, `max_open_risk_fraction`, `price_gap_loss_fraction`, `max_size_liquidity_fraction`, `halt_drawdown`, `network_fee_sol`, `account_deposit_sol`, `operator_rug_rate`.

- [ ] **Step 1: Write the failing test**

```python
import pytest
from pydantic import ValidationError

from prediction_engine.config import MemecoinSettings


def test_v2_defaults_are_the_amendment_2_values():
    s = MemecoinSettings()
    assert (s.plan_stop_pct, s.plan_partial_at_pct, s.plan_partial_fraction) == (10, 15, 0.5)
    assert (s.plan_trailing_pct, s.plan_cap_pct) == (10, 50)
    assert (s.plan_max_hold_seconds, s.plan_max_hold_after_partial_seconds) == (86400, 172800)
    assert s.reentry_cooldown_seconds == 86400
    assert s.entry_max_price_deviation == 0.05
    assert (s.capital_sol, s.entry_size_sol, s.cash_reserve_sol) == (0.2, 0.025, 0.08)
    assert (s.max_open_risk_fraction, s.price_gap_loss_fraction) == (0.5, 0.5)
    assert (s.max_size_liquidity_fraction, s.halt_drawdown) == (0.01, 0.2)
    assert (s.network_fee_sol, s.account_deposit_sol) == (0.0002, 0.00149)
    assert s.operator_rug_rate == 0.02


def test_v1_settings_are_unchanged():
    s = MemecoinSettings()
    assert (s.max_open_positions, s.take_profit_pct, s.stop_loss_pct, s.order_usd) == (3, 50, 20, 10)


@pytest.mark.parametrize("overrides", [
    {"plan_cap_pct": 15, "plan_partial_at_pct": 15},
    {"entry_size_sol": 0.3, "capital_sol": 0.2},
    {"cash_reserve_sol": 0.2, "capital_sol": 0.2},
    {"plan_max_hold_seconds": 7200, "plan_max_hold_after_partial_seconds": 3600},
])
def test_inconsistent_v2_settings_are_rejected(overrides):
    with pytest.raises(ValidationError):
        MemecoinSettings(**overrides)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_plan_config.py -q`
Expected: FAIL (attributes missing / `extra_forbidden`).

- [ ] **Step 3: Implement**

In `config.py`, after the `min_enter_probability` line add:

```python
    # operator v2 trade plan (Amendment 2, consolidated coins; starting values fixed a priori, never swept)
    plan_stop_pct: float = Field(default=10, gt=0, lt=100)
    plan_partial_at_pct: float = Field(default=15, gt=0)
    plan_partial_fraction: float = Field(default=0.5, gt=0, lt=1)
    plan_trailing_pct: float = Field(default=10, gt=0, lt=100)
    plan_cap_pct: float = Field(default=50, gt=0)
    plan_max_hold_seconds: int = Field(default=86400, gt=0)
    plan_max_hold_after_partial_seconds: int = Field(default=172800, gt=0)
    reentry_cooldown_seconds: int = Field(default=86400, ge=0)
    entry_max_price_deviation: float = Field(default=0.05, ge=0, lt=1)
    # operator v2 capital, in SOL
    capital_sol: float = Field(default=0.2, gt=0)
    entry_size_sol: float = Field(default=0.025, gt=0)
    cash_reserve_sol: float = Field(default=0.08, ge=0)
    max_open_risk_fraction: float = Field(default=0.5, gt=0, le=1)
    price_gap_loss_fraction: float = Field(default=0.5, gt=0, le=1)
    max_size_liquidity_fraction: float = Field(default=0.01, gt=0, le=1)
    halt_drawdown: float = Field(default=0.2, gt=0, lt=1)
    network_fee_sol: float = Field(default=0.0002, ge=0)
    account_deposit_sol: float = Field(default=0.00149, ge=0)
    operator_rug_rate: float = Field(default=0.02, ge=0, le=1)   # v2 only; ASSUMPTION (E6), V1 keeps rug_rate=0.10
```

and at the end of `validate_consistency`, before `return self`:

```python
        if self.plan_cap_pct <= self.plan_partial_at_pct:
            raise ValueError("plan_cap_pct must exceed plan_partial_at_pct")
        if self.entry_size_sol > self.capital_sol:
            raise ValueError("entry_size_sol must not exceed capital_sol")
        if self.cash_reserve_sol >= self.capital_sol:
            raise ValueError("cash_reserve_sol must be below capital_sol")
        if self.plan_max_hold_after_partial_seconds < self.plan_max_hold_seconds:
            raise ValueError("plan_max_hold_after_partial_seconds must not be below plan_max_hold_seconds")
```

Append to `config/example.toml` (end of `[memecoin]`):

```toml
# operator v2 (Amendment 2, consolidated coins). Starting values fixed a priori; never swept on evaluation data.
plan_stop_pct = 10
plan_partial_at_pct = 15
plan_partial_fraction = 0.5
plan_trailing_pct = 10
plan_cap_pct = 50
plan_max_hold_seconds = 86400
plan_max_hold_after_partial_seconds = 172800
reentry_cooldown_seconds = 86400
entry_max_price_deviation = 0.05
capital_sol = 0.2
entry_size_sol = 0.025
cash_reserve_sol = 0.08
max_open_risk_fraction = 0.5
price_gap_loss_fraction = 0.5      # price risk counted per open entry in the risk budget (the rug is drawn separately)
max_size_liquidity_fraction = 0.01
halt_drawdown = 0.2
network_fee_sol = 0.0002           # sensitivity 0.00046; measured on one quiet day
account_deposit_sol = 0.00149      # token-account deposit, locked and returned on full close
operator_rug_rate = 0.02           # ASSUMPTION (E6): share of v2 entries drawn unsellable; sensitivity 0.005 and 0.05
```

- [ ] **Step 4: Run tests**

Run: `python3 -m pytest tests/test_memecoin_plan_config.py tests/test_memecoin_config.py -q && ruff check src tests`
Expected: PASS; ruff only the 3 pre-existing warnings.

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/config.py config/example.toml tests/test_memecoin_plan_config.py
git commit -m "Add operator v2 trade plan and capital settings"
```

---

### Task 2: Trade plan and pure exit rules

**Files:**
- Create: `src/prediction_engine/memecoin/plan.py`
- Test: `tests/test_memecoin_plan.py`

**Interfaces:**
- Consumes: `MemecoinSettings` v2 fields (Task 1), `models.usd`.
- Produces:
  - `TradePlan(entry_price_usd, opened_at, stop_price_usd, partial_price_usd, partial_fraction, trailing_fraction, cap_price_usd, max_hold: timedelta, max_hold_after_partial: timedelta)` frozen.
  - `PlanState(peak_price_usd, partial_done=False)` mutable with `observe(price)`.
  - `PlanExit(kind, fraction, level_usd)` frozen; `kind` in `stop_loss | break_even_stop | trailing_stop | cap | partial | max_hold`; `level_usd` is the price a protective sell must not beat, `None` for objective sells.
  - `build_plan(entry_price_usd, opened_at, settings) -> TradePlan`; `evaluate_plan(plan, state, price_usd, now) -> PlanExit | None`.

- [ ] **Step 1: Write the failing tests**

```python
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.plan import PlanState, build_plan, evaluate_plan

T0 = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
ENTRY = Decimal("1.00")


def plan_and_state():
    plan = build_plan(ENTRY, T0, MemecoinSettings())
    return plan, PlanState(peak_price_usd=ENTRY)


def decide(price, *, state=None, seconds=60):
    plan, fresh = plan_and_state()
    state = state or fresh
    state.observe(Decimal(price))
    return evaluate_plan(plan, state, Decimal(price), T0 + timedelta(seconds=seconds))


def test_plan_levels_come_from_the_actual_fill():
    plan, _ = plan_and_state()
    assert plan.stop_price_usd == Decimal("0.90")
    assert plan.partial_price_usd == Decimal("1.15")
    assert plan.cap_price_usd == Decimal("1.50")
    assert plan.partial_fraction == Decimal("0.5")
    assert plan.trailing_fraction == Decimal("0.10")
    assert plan.max_hold == timedelta(hours=24)
    assert plan.max_hold_after_partial == timedelta(hours=48)


def test_nothing_happens_inside_the_band():
    assert decide("1.05") is None


def test_stop_loss_is_protective_with_its_level():
    exit_ = decide("0.89")
    assert (exit_.kind, exit_.fraction, exit_.level_usd) == ("stop_loss", Decimal(1), Decimal("0.90"))


def test_partial_sells_half_at_the_objective_without_a_floor():
    exit_ = decide("1.16")
    assert (exit_.kind, exit_.fraction, exit_.level_usd) == ("partial", Decimal("0.5"), None)


def test_cap_sells_everything_and_wins_over_the_partial():
    exit_ = decide("1.60")
    assert (exit_.kind, exit_.fraction, exit_.level_usd) == ("cap", Decimal(1), None)


def test_after_the_partial_the_stop_is_break_even():
    plan, state = plan_and_state()
    state.partial_done = True
    state.observe(Decimal("1.20"))
    exit_ = evaluate_plan(plan, state, Decimal("0.99"), T0 + timedelta(hours=1))
    assert (exit_.kind, exit_.level_usd) == ("break_even_stop", ENTRY)


def test_trailing_follows_the_observed_peak():
    plan, state = plan_and_state()
    state.partial_done = True
    state.observe(Decimal("1.30"))
    assert evaluate_plan(plan, state, Decimal("1.18"), T0 + timedelta(hours=1)) is None
    exit_ = evaluate_plan(plan, state, Decimal("1.17"), T0 + timedelta(hours=1))
    assert (exit_.kind, exit_.fraction, exit_.level_usd) == ("trailing_stop", Decimal(1), Decimal("1.170"))


def test_max_hold_is_24h_then_48h_after_the_partial():
    assert decide("1.05", seconds=86399) is None
    assert decide("1.05", seconds=86400).kind == "max_hold"
    plan, state = plan_and_state()
    state.partial_done = True
    state.observe(Decimal("1.20"))
    assert evaluate_plan(plan, state, Decimal("1.19"), T0 + timedelta(hours=47)) is None
    assert evaluate_plan(plan, state, Decimal("1.19"), T0 + timedelta(hours=48)).kind == "max_hold"
```

- [ ] **Step 2: Run to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_plan.py -q` — Expected: FAIL (module missing).

- [ ] **Step 3: Implement `plan.py`**

```python
"""Immutable per-position trade plan (operator v2) and its pure exit rules.

The plan is built from the ACTUAL fill price before anything else can happen and never changes. Protective exits
(stop, break-even, trailing) carry the price level they must not beat; objective exits (partial, cap) and the
time exit carry none. Checks are ordered protective first, so one observation never reports a target while a stop
is also breached.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .models import usd

ONE = Decimal(1)
HUNDRED = Decimal(100)


def _pct(value: float) -> Decimal:
    return usd(value) / HUNDRED


@dataclass(frozen=True)
class TradePlan:
    entry_price_usd: Decimal
    opened_at: datetime
    stop_price_usd: Decimal
    partial_price_usd: Decimal
    partial_fraction: Decimal
    trailing_fraction: Decimal
    cap_price_usd: Decimal
    max_hold: timedelta
    max_hold_after_partial: timedelta


@dataclass
class PlanState:
    peak_price_usd: Decimal
    partial_done: bool = False

    def observe(self, price_usd: Decimal) -> None:
        self.peak_price_usd = max(self.peak_price_usd, price_usd)


@dataclass(frozen=True)
class PlanExit:
    kind: str                      # stop_loss | break_even_stop | trailing_stop | cap | partial | max_hold
    fraction: Decimal              # share of the remaining quantity to sell
    level_usd: Decimal | None      # a protective sell never fills above this price; None for objective/time exits


def build_plan(entry_price_usd: Decimal, opened_at: datetime, settings: MemecoinSettings) -> TradePlan:
    return TradePlan(
        entry_price_usd=entry_price_usd,
        opened_at=opened_at,
        stop_price_usd=entry_price_usd * (ONE - _pct(settings.plan_stop_pct)),
        partial_price_usd=entry_price_usd * (ONE + _pct(settings.plan_partial_at_pct)),
        partial_fraction=usd(settings.plan_partial_fraction),
        trailing_fraction=_pct(settings.plan_trailing_pct),
        cap_price_usd=entry_price_usd * (ONE + _pct(settings.plan_cap_pct)),
        max_hold=timedelta(seconds=settings.plan_max_hold_seconds),
        max_hold_after_partial=timedelta(seconds=settings.plan_max_hold_after_partial_seconds),
    )


def evaluate_plan(plan: TradePlan, state: PlanState, price_usd: Decimal, now: datetime) -> PlanExit | None:
    """The exit this observation triggers, if any. The caller updates `state.observe(price)` first."""
    if state.partial_done:
        if price_usd <= plan.entry_price_usd:
            return PlanExit("break_even_stop", ONE, plan.entry_price_usd)
        trail_level = state.peak_price_usd * (ONE - plan.trailing_fraction)
        if price_usd <= trail_level:
            return PlanExit("trailing_stop", ONE, trail_level)
    elif price_usd <= plan.stop_price_usd:
        return PlanExit("stop_loss", ONE, plan.stop_price_usd)
    if price_usd >= plan.cap_price_usd:
        return PlanExit("cap", ONE, None)
    if not state.partial_done and price_usd >= plan.partial_price_usd:
        return PlanExit("partial", plan.partial_fraction, None)
    limit = plan.max_hold_after_partial if state.partial_done else plan.max_hold
    if now - plan.opened_at >= limit:
        return PlanExit("max_hold", ONE, None)
    return None
```

- [ ] **Step 4: Run tests**

Run: `python3 -m pytest tests/test_memecoin_plan.py -q && ruff check src tests` — Expected: PASS, only the 3 known warnings.

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/plan.py tests/test_memecoin_plan.py
git commit -m "Add immutable trade plan and pure exit rules for operator v2"
```

---

### Task 3: Engine v2 entries (sizing, risk budget, SOL accounting)

**Files:**
- Create: `src/prediction_engine/memecoin/engine_v2.py`
- Test: `tests/test_memecoin_engine_v2.py`

**Interfaces:**
- Consumes: `MemecoinSettings` (Task 1), `build_plan`/`PlanState`/`TradePlan` (Task 2), `simulator.SimConfig/quote_buy/quote_sell/is_unsellable`, `storage.TradeRepository`, `strategy.Enter/MemeStrategy/OpenPosition`.
- Produces: `MemeEngineV2(settings, strategy, *, run_id, sol_usd, trades=None)` with `process(snapshot)`, `finish()`, attributes `cash_sol`, `locked_sol`, `halted`, `halted_at`, `plans: dict[str, TradePlan]`, `sol_usd_by_trade: dict[str, Decimal]`, `trades: list[MemeTrade]`. Rejection reasons for buys: `no_sol_price`, `halted`, `size_over_liquidity_cap`, `risk_budget`, `insufficient_cash`, `price_deviation`, `no_snapshot_after_latency`, `session_ended_before_execution`, plus the simulator's (`slippage`, `no_liquidity`).

- [ ] **Step 1: Write the failing tests**

```python
from decimal import Decimal

import pytest
from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.engine_v2 import MemeEngineV2
from prediction_engine.memecoin.strategy import Enter, Exit

RATE = Decimal(100)


class Always:
    """Asks to enter whenever it holds nothing in the pool; the engine decides everything else."""

    name = "always"
    version = "1"

    def on_snapshot(self, snapshot, positions):
        return [] if positions else [Enter(Decimal(0), "always")]


def settings(**overrides):
    fields = {
        "dex_fee_rate": 0, "latency_seconds": 5, "operator_rug_rate": 0, "max_slippage": 0.5,
        "network_fee_sol": 0, "account_deposit_sol": 0,
    }
    fields.update(overrides)
    return MemecoinSettings(**fields)


def make_engine(strategy=None, sol_usd=None, **overrides):
    return MemeEngineV2(
        settings(**overrides), strategy or Always(), run_id="r", sol_usd=sol_usd or (lambda _s: RATE),
    )


def snap(pool="pool-1", at=0, price="1.00", liquidity="100000"):
    return make_snapshot(pool=pool, at=at, price=price, liquidity=liquidity)


def run(engine, snapshots):
    for snapshot in snapshots:
        engine.process(snapshot)
    engine.finish()
    return engine.trades


def only(trades, side, status=None):
    found = [t for t in trades if t.side == side and (status is None or t.status == status)]
    assert len(found) == 1, found
    return found[0]


def reasons(trades, side="buy", status="rejected"):
    return [t.reason for t in trades if t.side == side and t.status == status]


def test_buy_fills_on_the_next_snapshot_and_charges_sol():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=3, price="9"), snap(at=5)])
    buy = only(trades, "buy", "filled")
    assert buy.executed_at == snap(at=5).received_timestamp
    assert buy.usd_amount == Decimal("2.5")
    assert engine.cash_sol == Decimal("0.175")
    assert engine.sol_usd_by_trade[buy.trade_id] == RATE


def test_the_plan_is_fixed_at_the_fill_price():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5)])
    buy = only(trades, "buy", "filled")
    plan = engine.plans[buy.position_id]
    assert plan.entry_price_usd == buy.price_usd
    assert plan.stop_price_usd == pytest.approx(buy.price_usd * Decimal("0.9"))


def test_network_fee_and_account_deposit_leave_cash_but_the_deposit_is_locked():
    engine = make_engine(network_fee_sol=0.0002, account_deposit_sol=0.00149)
    run(engine, [snap(at=0), snap(at=5)])
    assert engine.cash_sol == Decimal("0.2") - Decimal("0.025") - Decimal("0.0002") - Decimal("0.00149")
    assert engine.locked_sol == Decimal("0.00149")


def test_size_over_one_percent_of_liquidity_is_rejected():
    engine = make_engine()
    trades = run(engine, [snap(at=0, liquidity="100"), snap(at=5, liquidity="100")])
    assert set(reasons(trades)) == {"size_over_liquidity_cap"}   # `Always` retries on every snapshot
    assert engine.cash_sol == Decimal("0.2")


def test_cash_reserve_limits_open_entries_to_four_with_default_capital():
    engine = make_engine()
    pools = [f"pool-{i}" for i in range(5)]
    trades = run(engine, [snap(p, 0) for p in pools] + [snap(p, 5) for p in pools])
    assert len([t for t in trades if t.side == "buy" and t.status == "filled"]) == 4
    assert set(reasons(trades)) == {"insufficient_cash"}


def test_open_risk_budget_counts_price_risk_per_entry():
    engine = make_engine(max_open_risk_fraction=0.1)
    trades = run(engine, [snap("a", 0), snap("b", 0), snap("a", 5), snap("b", 5)])
    assert len([t for t in trades if t.side == "buy" and t.status == "filled"]) == 1
    assert set(reasons(trades)) == {"risk_budget"}


def test_price_deviation_between_decision_and_fill_rejects_the_entry():
    engine = make_engine()
    trades = run(engine, [snap(at=0, price="1.00"), snap(at=5, price="1.10")])
    assert reasons(trades) == ["price_deviation", "session_ended_before_execution"]   # `Always` re-decides at 1.10
    assert engine.cash_sol == Decimal("0.2")


def test_a_non_positive_sol_rate_never_crashes_or_buys():
    engine = make_engine(sol_usd=lambda _s: Decimal(0))
    trades = run(engine, [snap(at=0), snap(at=5)])
    assert set(reasons(trades)) == {"no_sol_price"}
    assert engine.cash_sol == Decimal("0.2")


def test_engine_uses_the_operator_rug_rate_not_the_v1_one():
    engine = MemeEngineV2(MemecoinSettings(), Always(), run_id="r", sol_usd=lambda _s: RATE)
    assert engine._sim.rug_rate == Decimal("0.02")
    assert MemecoinSettings().rug_rate == 0.10


def test_the_strategy_cannot_choose_the_size_or_exit():
    class Loud:
        name = "loud"
        version = "1"

        def on_snapshot(self, snapshot, positions):
            if positions:
                return [Exit(positions[0].position_id, "strategy_exit")]
            return [Enter(Decimal("999"), "loud")]

    engine = make_engine(Loud())
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10)])
    assert only(trades, "buy", "filled").usd_amount == Decimal("2.5")
    assert [t for t in trades if t.side == "sell"] == []


def test_pending_buys_without_a_later_snapshot_expire_and_release_cash():
    engine = make_engine()
    trades = run(engine, [snap("a", 0), snap("b", 5000)])
    assert reasons(trades) == ["no_snapshot_after_latency", "session_ended_before_execution"]
    assert engine.cash_sol == Decimal("0.2")
```

- [ ] **Step 2: Run to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_engine_v2.py -q` — Expected: FAIL (module missing).

- [ ] **Step 3: Implement `engine_v2.py` (entries, marks, finish; exits come in Task 4)**

```python
"""Paper execution engine v2 (operator v2, Amendment 2): risk-sized entries, SOL accounting, plan-driven exits.

Differences from `engine.MemeEngine` (untouched, kept for the V1 replay and its preregistration):
- The strategy only decides ENTRIES. Its `Enter.usd` and any `Exit` it returns are ignored: size is
  `entry_size_sol`, exits come from the immutable `TradePlan` built on the actual fill.
- Cash is in SOL. Every quote is still computed in USD by `simulator.py` and converted with the SOL/USD rate of
  the snapshot being executed (`sol_usd`); a non-positive rate falls back to the last valid one.
- There is no slot cap: entries are limited by the risk budget, the cash reserve, the liquidity cap and the halt.
- Fills are on the first snapshot of the same pool at or after `decided_at + latency`, like V1.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .models import ZERO, MemeTrade, PoolSnapshot, usd
from .plan import PlanState, TradePlan, build_plan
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
        self._reserved = ZERO
        self._positions: dict[str, _Position] = {}
        self._pending: list[_Pending] = []
        self._last: dict[PoolKey, PoolSnapshot] = {}
        self._last_exit: dict[PoolKey, datetime] = {}
        self._last_rate: Decimal | None = None
        self._trade_counter = 0
        self._position_counter = 0

    # ------------------------------------------------------------------ public

    def process(self, snapshot: PoolSnapshot) -> None:
        key = (snapshot.network, snapshot.pool_address)
        self._expire_stale_buys(snapshot.received_timestamp)
        self._execute_due(snapshot, key)
        self._last[key] = snapshot
        held = [position.view() for position in self._positions.values() if position.key == key]
        for action in self._strategy.on_snapshot(snapshot, held):
            if isinstance(action, Enter):
                self._decide_enter(action, snapshot, key)
        if self._latency == timedelta(0):
            self._execute_due(snapshot, key)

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
        if any(p.key == key for p in self._positions.values()):
            return
        if any(o.key == key and o.kind == "buy" for o in self._pending):
            return
        last_exit = self._last_exit.get(key)
        if last_exit is not None and now - last_exit < timedelta(seconds=self._settings.reentry_cooldown_seconds):
            return
        self._position_counter += 1
        rate = self._rate(snapshot)
        order = _Pending(
            "buy", key, f"p{self._position_counter}", now, now + self._latency, action.reason, snapshot.price_usd,
            usd=self._size * rate if rate else ZERO,
        )
        reason = self._entry_rejection(snapshot, rate)
        if reason is not None:
            self._record_rejected_buy(order, now, reason, rate)
            return
        self._reserved += self._need
        self._pending.append(order)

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

    # ------------------------------------------------------------------ marking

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
```

- [ ] **Step 4: Run tests**

Run: `python3 -m pytest tests/test_memecoin_engine_v2.py -q && ruff check src tests` — Expected: PASS (10 tests), only the 3 known warnings. 

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/engine_v2.py tests/test_memecoin_engine_v2.py
git commit -m "Add engine v2 entries: risk-sized SOL entries with liquidity cap, reserve and price deviation guard"
```

---

### Task 4: Engine v2 plan-driven exits (stop, partial, trailing, cap, max hold, cooldown)

**Files:**
- Modify: `src/prediction_engine/memecoin/engine_v2.py`
- Modify: `tests/test_memecoin_engine_v2.py` (append)

**Interfaces:**
- Consumes: Task 2 `evaluate_plan`/`PlanExit`; Task 3 engine.
- Produces: filled sell trades whose `reason` is the plan exit kind (`stop_loss`, `break_even_stop`, `trailing_stop`, `cap`, `partial`, `max_hold`); `_last_exit` cooldown; `cash_sol`/`locked_sol` updated on sells (deposit returned on full close).

- [ ] **Step 1: Append the failing tests**

```python
def sells(trades):
    return [t for t in trades if t.side == "sell" and t.status == "filled"]


def test_stop_loss_gap_down_fills_at_the_observed_worse_price():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.85"), snap(at=20, price="0.60")])
    sell = only(trades, "sell", "filled")
    assert sell.reason == "stop_loss"
    assert sell.price_usd == pytest.approx(Decimal("0.60"), rel=Decimal("0.001"))


def test_protective_sell_never_fills_better_than_its_level():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.89"), snap(at=20, price="0.97")])
    sell = only(trades, "sell", "filled")
    plan = engine.plans[sell.position_id]
    assert sell.usd_amount == pytest.approx(sell.quantity * plan.stop_price_usd)
    assert sell.usd_amount < sell.quantity * Decimal("0.97")


def test_protective_ceiling_counts_the_dex_fee():
    engine = make_engine(dex_fee_rate=0.005)
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.89"), snap(at=20, price="0.97")])
    sell = only(trades, "sell", "filled")
    stop = engine.plans[sell.position_id].stop_price_usd
    assert sell.usd_amount == pytest.approx(sell.quantity * stop * Decimal("0.995"))


def test_partial_then_trailing_stop_close_the_position_in_two_steps():
    engine = make_engine()
    trades = run(engine, [
        snap(at=0), snap(at=5), snap(at=10, price="1.16"), snap(at=20, price="1.20"),
        snap(at=30, price="1.30"), snap(at=40, price="1.15"), snap(at=50, price="1.14"),
    ])
    first, second = sells(trades)
    assert [first.reason, second.reason] == ["partial", "trailing_stop"]
    assert second.quantity == pytest.approx(first.quantity)
    assert [t for t in trades if t.side == "mark"] == []
    assert engine.cash_sol > Decimal("0.2")


def test_break_even_stop_after_the_partial():
    engine = make_engine()
    trades = run(engine, [
        snap(at=0), snap(at=5), snap(at=10, price="1.16"), snap(at=20, price="1.17"),
        snap(at=30, price="0.99"), snap(at=40, price="0.98"),
    ])
    assert [t.reason for t in sells(trades)] == ["partial", "break_even_stop"]


def test_cap_sells_everything_without_a_floor():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="1.60"), snap(at=20, price="1.55")])
    sell = only(trades, "sell", "filled")
    assert sell.reason == "cap"
    assert sell.price_usd == pytest.approx(Decimal("1.55"), rel=Decimal("0.001"))


def test_max_hold_exits_after_24_hours():
    engine = make_engine()
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=86405), snap(at=86410)])
    assert only(trades, "sell", "filled").reason == "max_hold"


def test_reentry_in_the_same_pool_waits_for_the_cooldown():
    engine = make_engine()
    trades = run(engine, [
        snap(at=0), snap(at=5), snap(at=10, price="0.85"), snap(at=20, price="0.84"),
        snap(at=30, price="0.84"), snap(at=86430), snap(at=86440),
    ])
    buys = [t for t in trades if t.side == "buy"]
    assert [t.status for t in buys] == ["filled", "filled"]
    assert buys[1].executed_at == snap(at=86440).received_timestamp


def test_cash_effects_in_sol_reconcile_after_a_full_close_with_fees_and_deposit():
    engine = make_engine(dex_fee_rate=0.005, network_fee_sol=0.0002, account_deposit_sol=0.00149)
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.85"), snap(at=20, price="0.84")])
    assert engine.locked_sol == 0
    effect = sum(t.cash_effect for t in trades) / RATE
    assert engine.cash_sol - Decimal("0.2") == pytest.approx(effect, abs=Decimal("1e-12"))
```

- [ ] **Step 2: Run to verify they fail**

Run: `python3 -m pytest tests/test_memecoin_engine_v2.py -q` — Expected: the 8 new tests FAIL (no sells are ever produced).

- [ ] **Step 3: Implement**

Imports: change `from .plan import PlanState, TradePlan, build_plan` to `from .plan import PlanState, TradePlan, build_plan, evaluate_plan`.

In `process`, after `self._last[key] = snapshot` and before `held = ...`, add:

```python
        self._observe_positions(snapshot, key)
```

In `_execute_due`, replace the `if order.kind == "buy": self._execute_buy(order, snapshot)` body with:

```python
            if order.kind == "buy":
                self._execute_buy(order, snapshot)
            else:
                self._execute_sell(order, snapshot)
```

Add these methods (after `_execute_buy`):

```python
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
            self._last_exit[order.key] = now
        else:
            position.state.partial_done = True
            position.exit_pending = False
        self._record(self._trade(
            "sell", "filled", order.key, order.position_id, quantity=quantity, usd_amount=proceeds_usd,
            price_usd=proceeds_usd / quantity, fee_usd=quote.fee_usd, network_fee_usd=self._fee * rate,
            impact=quote.impact, reason=order.reason, decided_at=order.decided_at, executed_at=now,
        ), rate)
```

- [ ] **Step 4: Run tests**

Run: `python3 -m pytest tests/test_memecoin_engine_v2.py tests/test_memecoin_plan.py -q && ruff check src tests` — Expected: PASS. If a price assertion is off by rounding, loosen only the `rel` tolerance, never the logic.

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/engine_v2.py tests/test_memecoin_engine_v2.py
git commit -m "Add plan-driven exits to engine v2: stop, partial, trailing, cap, max hold, cooldown"
```

---

### Task 5: Equity, 20 % halt and marks of unsellable positions

**Files:**
- Modify: `src/prediction_engine/memecoin/engine_v2.py`
- Modify: `tests/test_memecoin_engine_v2.py` (append)

**Interfaces:**
- Produces: `MemeEngineV2.equity_sol() -> Decimal` (cash + locked deposits + positions valued by `quote_sell` on their last snapshot; stuck or `is_unsellable` positions are zero); `halted`/`halted_at` set once equity ≤ `capital_sol * (1 - halt_drawdown)`; after the halt no entries (`halted` rejection) and every non-stuck position is queued for sale with reason `halt_liquidation`.

- [ ] **Step 1: Append the failing tests**

```python
def test_equity_counts_cash_deposit_and_marked_positions():
    engine = make_engine(account_deposit_sol=0.00149)
    run_until = [snap(at=0), snap(at=5), snap(at=10, price="1.05")]
    for s in run_until:
        engine.process(s)
    assert engine.equity_sol() == pytest.approx(
        Decimal("0.2") - Decimal("0.025") + Decimal("0.025") * Decimal("1.05"), abs=Decimal("0.0001"),
    )


def test_two_rugs_halt_the_engine_and_block_later_entries():
    engine = make_engine(operator_rug_rate=1)
    trades = run(engine, [snap(p, 0) for p in "abc"] + [snap(p, 5) for p in "abc"])
    assert len([t for t in trades if t.side == "buy" and t.status == "filled"]) == 2
    assert set(reasons(trades)) == {"halted"}
    assert engine.halted
    assert engine.halted_at == snap("b", 5).received_timestamp


def test_after_the_halt_sellable_positions_are_liquidated():
    engine = make_engine(halt_drawdown=0.01, plan_stop_pct=90)
    trades = run(engine, [snap(at=0), snap(at=5), snap(at=10, price="0.80"), snap(at=20, price="0.80")])
    assert engine.halted
    assert only(trades, "sell", "filled").reason == "halt_liquidation"


def test_unsellable_positions_are_marked_at_zero_at_the_end():
    engine = make_engine(operator_rug_rate=1, halt_drawdown=0.9)
    trades = run(engine, [snap(at=0), snap(at=5)])
    mark = only(trades, "mark")
    assert (mark.reason, mark.usd_amount) == ("unsellable_at_end", Decimal(0))
```

- [ ] **Step 2: Run to verify they fail**

Run: `python3 -m pytest tests/test_memecoin_engine_v2.py -q` — Expected: the new tests FAIL (`equity_sol` missing; no halt).

- [ ] **Step 3: Implement**

In `process`, after the strategy loop and before `if self._latency == timedelta(0):`, add `self._check_halt(snapshot.received_timestamp)`.

Add methods (after `_execute_sell`):

```python
    def equity_sol(self) -> Decimal:
        """Cash plus locked deposits plus open positions valued by selling them on their last snapshot.

        A position that `is_unsellable` (the rug draw) is valued at zero from its fill, so the halt sees rugs.
        """
        total = self.cash_sol + self.locked_sol
        for position in self._positions.values():
            if position.stuck or is_unsellable(position.key[0], position.key[1], self._sim):
                continue
            snapshot = self._last[position.key]
            rate = self._rate(snapshot)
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
```

- [ ] **Step 4: Run tests**

Run: `python3 -m pytest tests/test_memecoin_engine_v2.py -q && python3 -m pytest -q && ruff check src tests`
Expected: all new tests PASS; full suite green (695 + new); ruff only the 3 known warnings.

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/engine_v2.py tests/test_memecoin_engine_v2.py
git commit -m "Add equity, 20% drawdown halt and liquidation to engine v2"
```

---

### Task 6: Determinism check, docs and roadmap

**Files:**
- Modify: `tests/test_memecoin_engine_v2.py` (append)
- Modify: `docs/ROADMAP.md` (plan A row)

- [ ] **Step 1: Write the determinism test**

```python
def test_same_input_gives_the_same_trades_and_cash():
    def once():
        engine = make_engine(operator_rug_rate=0.3, seed=7)
        sequence = [snap(p, t, price=price) for t, price in [(0, "1"), (5, "1"), (10, "1.2"), (20, "1.1"), (30, "0.8")]
                    for p in ("a", "b", "c")]
        run(engine, sequence)
        return [t.model_dump() for t in engine.trades], engine.cash_sol, engine.locked_sol

    assert once() == once()
```

- [ ] **Step 2: Run it**

Run: `python3 -m pytest tests/test_memecoin_engine_v2.py -q` — Expected: PASS (the engine is deterministic by construction; if it fails, the failure is a real bug to fix in `engine_v2.py`, e.g. set iteration order).

- [ ] **Step 3: Update `docs/ROADMAP.md`**

In the "Detalle del próximo punto" table, change plan A's row to start with `**HECHO** (motor v2: plan inmutable, tamaño por riesgo, ventas parciales, trailing, SOL, parada del 20 %; falta cablearlo en replay/operador, plan C)` and add a row `| A2 | Estrategias para consolidadas (ruptura 24 h, reversión tras caída) y regla de universo | A, B |`. Keep the plan table's other rows as they are.

- [ ] **Step 4: Full verification**

Run: `python3 -m pytest -q && ruff check src tests`
Expected: all pass; ruff only the 3 pre-existing warnings.

- [ ] **Step 5: Commit**

```bash
git add tests/test_memecoin_engine_v2.py docs/ROADMAP.md
git commit -m "Pin engine v2 determinism and mark plan A done in the roadmap"
```

---

## Self-Review (done while writing)

- **Spec coverage:** §4.3 plan inmutable, tamaño por el motor, ventas parciales/trailing, ejecución en la siguiente observación, SOL → Tasks 2-4. §6 levels → Task 1 defaults + Task 2. §7 capital (size, reserve, risk, liquidity cap, halt, fees, deposit) → Tasks 1, 3, 5. Cooldown → Task 4. Not in this plan (by design, in other plans): feed/universe (B), operator/portfolios per strategy/advantage register/persistence v8 (C), bootstrap and report v2 (D), deployment (E), strategies for consolidated coins (A2), unseen-position procedure (B/C).
- **Placeholders:** none.
- **Type consistency:** `PlanExit.kind` strings equal the `reason` asserted in Task 4 tests; `_Pending` fields used in Tasks 3-5 are all defined in Task 3; `equity_sol`, `halted_at`, `plans`, `sol_usd_by_trade`, `locked_sol` are defined before use.
- **Known soft spot:** Task 4 price assertions depend on tiny impact (liquidity 100 000 USD, size 2.5 USD) so `rel=0.001` holds; do not shrink the test liquidity.
