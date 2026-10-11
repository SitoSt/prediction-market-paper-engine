# Agent loop, plan 1: provider interface, `rules` provider and `AgentGated` — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a pluggable judgment-provider interface, a free deterministic `rules` provider and an `agent_gated_rules` strategy that the existing `replay`/`compare`/`report` commands can run against recorded meme coin snapshots, plus the pre-registration document that fixes its questions and criteria before any evaluation.

**Architecture:** A provider is a pure function `judge(snapshot) -> Verdict` (rug risk and entry probability). `AgentGated` is a deterministic `MemeStrategy`: it keeps the shared eligibility and exit rules and enters only when the provider's verdict passes two thresholds. Because `rules` is pure, replay stays deterministic without storing judgments; storing them in `meme_judgments` is needed only for non-deterministic LLM providers and belongs to plan 2.

**Tech Stack:** Python 3.12, Pydantic-free dataclasses for `Verdict`, `Decimal` money/probabilities, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-10-11-agent-loop-paper-design.md` (sections 2, 3, 4.1, 5, 7 and step 1–2 of section 8). Out of scope here: any LLM backend, the live loop, the cost budget, social data (plans 2+).

## Global Constraints

- Paper only. No wallets, keys, signing or live endpoints (CLAUDE.md).
- Money and probabilities are `Decimal`; build them with `usd(...)` or `Decimal("...")` from strings, never from floats.
- Timestamps are timezone-aware UTC.
- Strategies see one snapshot and the positions held in its pool; they never read the clock or call the network.
- Code, comments and commit messages in English; docs in Spanish.
- TDD: failing test first. Small commits. Commit trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- `ruff check src tests` must not gain warnings (3 pre-existing in `config.py`, `database.py`).
- Do not `git push`.
- Thresholds and rule weights are experimental placeholders, not recommendations, and must not be tuned after looking at evaluation data (pre-registration, Task 5).

## Review Focus

- Provider raises `ProviderError` → `AgentGated` must not enter and must not crash; any other exception must propagate (never hide bugs). Pinned in Task 2.
- Threshold boundaries: `rug_risk == max_rug_risk` and `enter == min_enter_probability` must enter. Pinned in Task 2.
- Ineligible pool or pool with an open position must not call the provider (budget pre-filter, spec §5). Pinned in Task 2.
- Zero liquidity or missing FDV in a snapshot must not crash `RulesProvider` (division guard). Pinned in Task 1.
- Replay of the same range twice gives identical trades (determinism). Pinned in Task 4.

## File Structure

- Create `src/prediction_engine/memecoin/agents.py` — `Verdict`, `ProviderError`, `JudgmentProvider` protocol, `RulesProvider`.
- Modify `src/prediction_engine/memecoin/strategy.py` — add shared `momentum_entry_ok`.
- Modify `src/prediction_engine/memecoin/strategies.py` — use `momentum_entry_ok` in `NewPoolMomentum`; add `AgentGated`; register `agent_gated_rules`.
- Modify `src/prediction_engine/config.py` (`MemecoinSettings`) — `max_rug_risk`, `min_enter_probability`.
- Modify `config/example.toml` — document the two settings.
- Create `tests/test_memecoin_agents.py` — provider, strategy and replay tests.
- Create `docs/research/agent-loop-preregistration.md` — pre-registration.
- Modify `docs/HANDOFF.md`, `CLAUDE.md` — pointers.

---

### Task 1: Verdict, provider protocol and `RulesProvider`

**Files:**
- Create: `src/prediction_engine/memecoin/agents.py`
- Modify: `src/prediction_engine/memecoin/strategy.py` (append `momentum_entry_ok` after `exit_actions`)
- Modify: `src/prediction_engine/memecoin/strategies.py:30-41` (`NewPoolMomentum` uses the shared function)
- Test: `tests/test_memecoin_agents.py`

**Interfaces:**
- Produces:
  - `Verdict(rug_risk: Decimal, enter: Decimal)` frozen dataclass, both in `[0, 1]`.
  - `class ProviderError(Exception)`.
  - `class JudgmentProvider(Protocol)` with `name: str`, `version: str`, `judge(self, snapshot: PoolSnapshot) -> Verdict`.
  - `RulesProvider(settings: MemecoinSettings)` with `name = "rules"`, `version = "1"`.
  - `momentum_entry_ok(snapshot: PoolSnapshot, settings: MemecoinSettings) -> bool` in `strategy.py`.

- [ ] **Step 1: Run the full suite for a baseline**

Run: `python3 -m pytest -q`
Expected: all green (678 at last count). Note the number.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_memecoin_agents.py`:

```python
from decimal import Decimal

from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.agents import RulesProvider, Verdict
from prediction_engine.memecoin.strategy import momentum_entry_ok

S = MemecoinSettings()


def with_fdv(snapshot, fdv):
    return snapshot.model_copy(update={"fdv_usd": fdv})


def test_clean_pool_has_only_the_base_risk_and_a_momentum_entry():
    verdict = RulesProvider(S).judge(make_snapshot(buys=9, sells=3, change="10"))
    assert verdict == Verdict(rug_risk=Decimal("0.05"), enter=Decimal(1))


def test_each_risk_factor_adds_its_weight():
    provider = RulesProvider(S)
    base = make_snapshot()
    assert provider.judge(make_snapshot(liquidity="6000")).rug_risk == Decimal("0.30")      # < 10k
    assert provider.judge(make_snapshot(liquidity="15000")).rug_risk == Decimal("0.15")     # < 20k
    assert provider.judge(make_snapshot(created_ago=400)).rug_risk == Decimal("0.20")       # age < 600 s
    assert provider.judge(make_snapshot(buys=2, sells=5)).rug_risk == Decimal("0.25")       # sells > buys
    assert provider.judge(make_snapshot(change="150")).rug_risk == Decimal("0.20")          # already pumped
    assert provider.judge(with_fdv(base, Decimal(2_000_000))).rug_risk == Decimal("0.30")   # fdv/liq 100 > 50
    assert provider.judge(with_fdv(base, None)).rug_risk == Decimal("0.15")                 # unknown fdv


def test_risk_is_clipped_to_one():
    snapshot = with_fdv(
        make_snapshot(liquidity="6000", created_ago=400, buys=2, sells=5, change="150"), Decimal(2_000_000)
    )
    assert RulesProvider(S).judge(snapshot).rug_risk == Decimal(1)       # raw sum is 1.05


def test_zero_liquidity_does_not_crash_the_provider():
    verdict = RulesProvider(S).judge(make_snapshot(liquidity="0"))
    assert verdict.rug_risk == Decimal("0.55")      # 0.05 base + 0.25 (liquidity < 10k) + 0.25 (zero liquidity counts as thin)


def test_enter_probability_follows_the_momentum_band():
    provider = RulesProvider(S)
    assert provider.judge(make_snapshot(buys=9, sells=3, change="10")).enter == Decimal(1)
    assert provider.judge(make_snapshot(buys=4, sells=3, change="10")).enter == Decimal(0)
    assert provider.judge(make_snapshot(buys=9, sells=3, change="4.9")).enter == Decimal(0)


def test_momentum_entry_ok_matches_the_band_edges():
    assert momentum_entry_ok(make_snapshot(buys=9, sells=3, change="5"), S)
    assert momentum_entry_ok(make_snapshot(buys=9, sells=3, change="200"), S)
    assert not momentum_entry_ok(make_snapshot(buys=9, sells=3, change="200.1"), S)
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_memecoin_agents.py -q`
Expected: FAIL with `ModuleNotFoundError: prediction_engine.memecoin.agents`.

- [ ] **Step 4: Add `momentum_entry_ok` to `strategy.py`**

Append at the end of `src/prediction_engine/memecoin/strategy.py`:

```python
def momentum_entry_ok(snapshot: PoolSnapshot, settings: MemecoinSettings) -> bool:
    """Buy pressure plus a moderate 5-minute rise: the entry condition shared by momentum and the rules provider."""
    window = snapshot.windows["m5"]
    ratio = Decimal(window.buys) / Decimal(max(window.sells, 1))
    low = usd(settings.min_price_change_m5_pct)
    high = usd(settings.max_price_change_m5_pct)
    return ratio >= usd(settings.min_buy_sell_ratio) and low <= window.price_change_pct <= high
```

- [ ] **Step 5: Make `NewPoolMomentum` use it**

In `src/prediction_engine/memecoin/strategies.py`, add `momentum_entry_ok` to the `from .strategy import (...)` list, then replace the body of `NewPoolMomentum.on_snapshot` after the eligibility check:

```python
        if momentum_entry_ok(snapshot, self._settings):
            return [Enter(usd(self._settings.order_usd), "momentum")]
        return []
```

(Delete the now-unused `window`, `ratio`, `low`, `high` lines and the unused `Decimal` import only if nothing else in the file uses it; `RandomEligible._draw` still does, so keep it.)

- [ ] **Step 6: Create `agents.py`**

```python
"""Judgment providers for the agent loop. A provider turns one snapshot into a verdict.

`RulesProvider` is the free, deterministic baseline; LLM providers implement the same protocol later.
A provider that cannot answer raises `ProviderError`; callers must then NOT trade the pool.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from prediction_engine.config import MemecoinSettings

from .models import PoolSnapshot
from .strategy import momentum_entry_ok

ZERO = Decimal(0)
ONE = Decimal(1)


class ProviderError(Exception):
    """The provider could not produce a verdict for this snapshot (timeout, budget, bad output)."""


@dataclass(frozen=True)
class Verdict:
    rug_risk: Decimal          # estimated probability the pool is a rug, 0..1
    enter: Decimal             # probability the entry is worth taking, 0..1


class JudgmentProvider(Protocol):
    name: str
    version: str

    def judge(self, snapshot: PoolSnapshot) -> Verdict: ...


class RulesProvider:
    """Additive rug-risk heuristic plus the momentum entry signal. Weights are placeholders, not fitted."""

    name = "rules"
    version = "1"

    def __init__(self, settings: MemecoinSettings):
        self._settings = settings

    def judge(self, snapshot: PoolSnapshot) -> Verdict:
        risk = Decimal("0.05")
        if snapshot.liquidity_usd < 10_000:
            risk += Decimal("0.25")
        elif snapshot.liquidity_usd < 20_000:
            risk += Decimal("0.10")
        if snapshot.age_seconds < 600:
            risk += Decimal("0.15")
        window = snapshot.windows["m5"]
        if window.sells > window.buys:
            risk += Decimal("0.20")
        if snapshot.fdv_usd is None:
            risk += Decimal("0.10")
        elif snapshot.liquidity_usd == 0 or snapshot.fdv_usd / snapshot.liquidity_usd > 50:
            risk += Decimal("0.25")
        if window.price_change_pct > 100:
            risk += Decimal("0.15")
        enter = ONE if momentum_entry_ok(snapshot, self._settings) else ZERO
        return Verdict(rug_risk=min(risk, ONE), enter=enter)
```

- [ ] **Step 7: Run tests**

Run: `python3 -m pytest tests/test_memecoin_agents.py tests/test_memecoin_strategies.py -q`
Expected: PASS (the existing momentum tests guard the refactor).

- [ ] **Step 8: Commit**

```bash
git add src/prediction_engine/memecoin/agents.py src/prediction_engine/memecoin/strategy.py src/prediction_engine/memecoin/strategies.py tests/test_memecoin_agents.py
git commit -m "Add judgment provider interface and deterministic rules provider" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Settings and the `AgentGated` strategy

**Files:**
- Modify: `src/prediction_engine/config.py` (after `random_entry_probability`, line ~109)
- Modify: `config/example.toml` (end of the `[memecoin]` block)
- Modify: `src/prediction_engine/memecoin/strategies.py`
- Test: `tests/test_memecoin_agents.py` (append)

**Interfaces:**
- Consumes: `Verdict`, `ProviderError`, `JudgmentProvider` (Task 1); `exit_actions`, `is_eligible`, `Enter` (`strategy.py`).
- Produces: `MemecoinSettings.max_rug_risk: float = 0.35`, `MemecoinSettings.min_enter_probability: float = 0.5`; `AgentGated(settings, provider)` with `name = f"agent_gated_{provider.name}"`, `version = f"1+{provider.version}"`.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_memecoin_agents.py`)

```python
from datetime import timedelta  # noqa: E402  (keep with the other imports when pasting)

import pytest

from prediction_engine.memecoin.agents import ProviderError
from prediction_engine.memecoin.strategies import AgentGated, NewPoolMomentum
from prediction_engine.memecoin.strategy import Enter, Exit, OpenPosition
from memecoin_helpers import NOW


class StubProvider:
    name = "stub"
    version = "9"

    def __init__(self, verdict=None, error=None):
        self.verdict, self.error, self.calls = verdict, error, 0

    def judge(self, snapshot):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.verdict


def held(exit_pending=False):
    return OpenPosition(
        position_id="p1", network="solana", pool_address="pool-1", quantity=Decimal(1000),
        cost_usd=Decimal(10), entry_price_usd=Decimal("0.01"), opened_at=NOW, exit_pending=exit_pending,
    )


def test_identity_includes_the_provider():
    strategy = AgentGated(S, StubProvider(Verdict(Decimal(0), Decimal(1))))
    assert (strategy.name, strategy.version) == ("agent_gated_stub", "1+9")


def test_enters_when_the_verdict_passes_both_thresholds():
    provider = StubProvider(Verdict(Decimal("0.2"), Decimal("0.9")))
    assert AgentGated(S, provider).on_snapshot(make_snapshot(), []) == [Enter(Decimal(10), "agent_gated")]


def test_thresholds_are_inclusive():
    boundary = Verdict(rug_risk=Decimal("0.35"), enter=Decimal("0.5"))
    assert AgentGated(S, StubProvider(boundary)).on_snapshot(make_snapshot(), []) != []
    assert AgentGated(S, StubProvider(Verdict(Decimal("0.36"), Decimal(1)))).on_snapshot(make_snapshot(), []) == []
    assert AgentGated(S, StubProvider(Verdict(Decimal(0), Decimal("0.49")))).on_snapshot(make_snapshot(), []) == []


def test_provider_error_means_no_entry_and_no_crash():
    provider = StubProvider(error=ProviderError("timeout"))
    assert AgentGated(S, provider).on_snapshot(make_snapshot(), []) == []
    assert provider.calls == 1


def test_unexpected_exceptions_are_not_swallowed():
    with pytest.raises(ZeroDivisionError):
        AgentGated(S, StubProvider(error=ZeroDivisionError())).on_snapshot(make_snapshot(), [])


def test_ineligible_pool_does_not_call_the_provider():
    provider = StubProvider(Verdict(Decimal(0), Decimal(1)))
    assert AgentGated(S, provider).on_snapshot(make_snapshot(liquidity="100"), []) == []
    assert provider.calls == 0


def test_held_position_only_exits_and_does_not_call_the_provider():
    provider = StubProvider(Verdict(Decimal(0), Decimal(1)))
    strategy = AgentGated(S, provider)
    assert strategy.on_snapshot(make_snapshot(price="0.02"), [held()]) == [Exit("p1", "take_profit")]
    assert strategy.on_snapshot(make_snapshot(price="0.02"), [held(exit_pending=True)]) == []
    assert provider.calls == 0


def test_rules_gate_blocks_a_risky_pool_that_plain_momentum_would_buy():
    risky = make_snapshot(liquidity="6000", created_ago=400, buys=9, sells=3, change="10")   # risk 0.45
    assert NewPoolMomentum(S).on_snapshot(risky, []) == [Enter(Decimal(10), "momentum")]
    assert AgentGated(S, RulesProvider(S)).on_snapshot(risky, []) == []
    clean = make_snapshot(buys=9, sells=3, change="10")
    assert AgentGated(S, RulesProvider(S)).on_snapshot(clean, []) == [Enter(Decimal(10), "agent_gated")]
```

(When pasting, move the new imports to the top of the file so `ruff` stays clean.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_memecoin_agents.py -q`
Expected: FAIL with `ImportError: cannot import name 'AgentGated'`.

- [ ] **Step 3: Add the settings**

In `src/prediction_engine/config.py`, after the `random_entry_probability` line inside `MemecoinSettings`:

```python
    max_rug_risk: float = Field(default=0.35, ge=0, le=1)           # agent-gated: skip pools judged riskier than this
    min_enter_probability: float = Field(default=0.5, gt=0, le=1)   # agent-gated: minimum verdict.enter to buy
```

In `config/example.toml`, after the `seed = 0` line of the `[memecoin]` block:

```toml
max_rug_risk = 0.35                 # agent_gated_*: skip pools whose judged rug risk is above this (placeholder)
min_enter_probability = 0.5         # agent_gated_*: minimum judged entry probability (placeholder)
```

- [ ] **Step 4: Implement `AgentGated`**

In `src/prediction_engine/memecoin/strategies.py` add imports `from .agents import JudgmentProvider, ProviderError` (and `RulesProvider` for Task 3), then add the class after `RandomEligible`:

```python
class AgentGated:
    """Shared eligibility and exits; enters only when a judgment provider's verdict passes both thresholds.

    A provider error means no entry: an unanswered pool is never traded on an optimistic default.
    """

    def __init__(self, settings: MemecoinSettings, provider: JudgmentProvider):
        self._settings = settings
        self._provider = provider
        self.name = f"agent_gated_{provider.name}"
        self.version = f"1+{provider.version}"

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        if positions:
            return list(exit_actions(positions, snapshot, self._settings))
        if not is_eligible(snapshot, self._settings):
            return []
        try:
            verdict = self._provider.judge(snapshot)
        except ProviderError:
            return []
        if (
            verdict.enter >= usd(self._settings.min_enter_probability)
            and verdict.rug_risk <= usd(self._settings.max_rug_risk)
        ):
            return [Enter(usd(self._settings.order_usd), "agent_gated")]
        return []
```

- [ ] **Step 5: Run tests**

Run: `python3 -m pytest tests/test_memecoin_agents.py tests/test_memecoin_config.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/prediction_engine/config.py config/example.toml src/prediction_engine/memecoin/strategies.py tests/test_memecoin_agents.py
git commit -m "Add agent-gated strategy and its thresholds" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Register `agent_gated_rules`

**Files:**
- Modify: `src/prediction_engine/memecoin/strategies.py` (`_FACTORIES`)
- Test: `tests/test_memecoin_agents.py` (append)

**Interfaces:**
- Consumes: `AgentGated`, `RulesProvider`.
- Produces: `"agent_gated_rules"` in `STRATEGY_NAMES`; `build_strategy("agent_gated_rules", settings)` returns an `AgentGated` whose `name == "agent_gated_rules"`. The CLI `--strategy` choices and `compare --strategies` pick it up automatically from `STRATEGY_NAMES`.

- [ ] **Step 1: Write the failing test**

```python
from prediction_engine.memecoin.strategies import STRATEGY_NAMES, build_strategy


def test_agent_gated_rules_is_registered_and_round_trips_by_name():
    assert "agent_gated_rules" in STRATEGY_NAMES
    strategy = build_strategy("agent_gated_rules", S)
    assert strategy.name == "agent_gated_rules" and strategy.version == "1+1"
```

- [ ] **Step 2: Run to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_agents.py::test_agent_gated_rules_is_registered_and_round_trips_by_name -q`
Expected: FAIL (`not in STRATEGY_NAMES`).

- [ ] **Step 3: Register it**

Replace `_FACTORIES` in `strategies.py`:

```python
_FACTORIES = {
    NewPoolMomentum.name: NewPoolMomentum,
    RandomEligible.name: RandomEligible,
    NoTrade.name: NoTrade,
    "agent_gated_rules": lambda settings: AgentGated(settings, RulesProvider(settings)),
}
```

Add `RulesProvider` to the `from .agents import` line. The report code strips the `meme:` prefix from the run's strategy name and calls `build_strategy`, so the registered key must equal `AgentGated.name` for the rules provider (`agent_gated_rules`); the test above pins that.

- [ ] **Step 4: Run tests**

Run: `python3 -m pytest tests/test_memecoin_agents.py tests/test_memecoin_strategies.py tests/test_memecoin_cli.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/strategies.py tests/test_memecoin_agents.py
git commit -m "Register the rules-gated strategy" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Replay behaviour and determinism

**Files:**
- Test: `tests/test_memecoin_agents.py` (append)

**Interfaces:**
- Consumes: `run_in_memory(settings, strategy_name, source, start, end, *, run_id="memory") -> list[MemeTrade]` (`replay.py`), `SnapshotRepository.append(network, pool_address, source, received, raw)`, `Database.open(path)`.

- [ ] **Step 1: Write the tests**

```python
from memecoin_helpers import raw_item

from prediction_engine.memecoin.replay import run_in_memory
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database

SIM = MemecoinSettings(rug_rate=0, max_slippage=0.5, max_open_positions=5)


def seeded(tmp_path, *, clean_liquidity="20000", risky_liquidity="6000"):
    database = Database.open(tmp_path / "m.db")
    repo = SnapshotRepository(database)
    for pool, liquidity, created in (
        ("clean", clean_liquidity, "2026-10-09T11:50:00Z"),     # age 600 s at NOW
        ("risky", risky_liquidity, "2026-10-09T11:53:20Z"),     # age 400 s at NOW
    ):
        for seconds, price in [(0, "0.01"), (10, "0.01"), (30, "0.02"), (60, "0.02")]:
            repo.append(
                "solana", pool, "geckoterminal", NOW + timedelta(seconds=seconds),
                raw_item(pool, price=price, liquidity=liquidity, created_at=created, buys=9, sells=3),
            )
    return database


def test_gated_replay_skips_the_risky_pool_that_momentum_enters(tmp_path):
    database = seeded(tmp_path)
    start, end = NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    momentum = run_in_memory(SIM, "new_pool_momentum", database, start, end)
    gated = run_in_memory(SIM, "agent_gated_rules", database, start, end)
    bought = lambda trades: sorted({t.pool_address for t in trades if t.side == "buy" and t.status == "filled"})
    assert bought(momentum) == ["clean", "risky"]
    assert bought(gated) == ["clean"]


def test_gated_replay_is_deterministic(tmp_path):
    database = seeded(tmp_path)
    start, end = NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    first = run_in_memory(SIM, "agent_gated_rules", database, start, end, run_id="r")
    second = run_in_memory(SIM, "agent_gated_rules", database, start, end, run_id="r")
    assert [t.model_dump() for t in first] == [t.model_dump() for t in second]
```

- [ ] **Step 2: Run the tests**

Run: `python3 -m pytest tests/test_memecoin_agents.py -q`
Expected: PASS. If `bought(momentum)` does not list both pools, the seed's `raw_item` window values do not satisfy momentum (10 % change, ratio 3) or the pool is ineligible; check with `NewPoolMomentum(SIM).on_snapshot(...)` on the parsed snapshot before changing the assertion. Do not weaken the assertion to make it pass.

- [ ] **Step 3: Full suite and lint**

Run: `python3 -m pytest -q && ruff check src tests`
Expected: suite green with more tests than the Task 1 baseline; `ruff` shows only the 3 pre-existing warnings.

- [ ] **Step 4: Commit**

```bash
git add tests/test_memecoin_agents.py
git commit -m "Test gated replay against momentum and for determinism" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Pre-registration, smoke run and handoff

**Files:**
- Create: `docs/research/agent-loop-preregistration.md`
- Modify: `docs/HANDOFF.md`, `CLAUDE.md`

- [ ] **Step 1: Write the pre-registration (Spanish), before any evaluation**

Create `docs/research/agent-loop-preregistration.md` with these sections and this content:

```markdown
# Preregistro de la capa de agentes (rules), fijado el 11-oct-2026

Mismo espíritu que `memecoin-go-no-go.md`: lo que sigue se fija **antes** de evaluar y no se ajusta después. Cambiar algo exige un commit aparte con motivo y una versión nueva del proveedor (`rules` v2); la evaluación de la versión nueva empieza solo con datos posteriores a ese commit.

## Qué se evalúa
`agent_gated_rules` (v `1+1`): mismas reglas de elegibilidad y salida que el resto; entra si `rug_risk <= 0,35` y `enter >= 0,5`. Pesos de `rug_risk` y umbrales son los del código en el commit de este documento. No se han ajustado con ningún dato.

## Comparaciones
`agent_gated_rules` frente a `new_pool_momentum` (¿aporta algo el filtro?), `random_eligible` (la línea nula) y `no_trade`. Mismos pools, periodo, costes y `rug_rate` en 0,10 y 0,30.

## Datos de evaluación
Solo snapshots recibidos **después** del commit de este documento. Los anteriores sirven únicamente para pruebas de humo, no para el veredicto. Antes de evaluar se hace copia con `sqlite3 data/memecoin.db ".backup copia.db"`.

## Criterios
Los de `memecoin-go-no-go.md` sin cambios (500+ entradas, 4+ semanas, intervalo bootstrap del 95 % de la diferencia con `random_eligible` que excluya cero, rug 0,10 y 0,30, latencia doble, cola de pérdidas, estabilidad por mitades). Criterio adicional para esta capa: para decir que el filtro aporta, `agent_gated_rules` debe superar también a `new_pool_momentum` con el mismo criterio de intervalo; si solo iguala a momentum, el filtro no aporta.

## Fecha más temprana de veredicto
Cuatro semanas completas tras el commit y al menos 500 entradas simuladas de `agent_gated_rules`. Antes de eso, ninguna conclusión.

## No cuenta como evidencia
Pruebas de humo, resultados con datos previos al commit, ajustes de pesos o umbrales tras ver resultados, o menos de 500 entradas.
```

- [ ] **Step 2: Commit the pre-registration on its own, before the smoke run**

```bash
git add docs/research/agent-loop-preregistration.md
git commit -m "Pre-register the rules-gated agent strategy criteria" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 3: Smoke run on a backup (not an evaluation)**

```bash
mkdir -p /tmp/agentloop && sqlite3 data/memecoin.db ".backup /tmp/agentloop/memecoin.db"
prediction-engine memecoin compare --data-dir /tmp/agentloop --strategies agent_gated_rules,new_pool_momentum,random_eligible,no_trade --from 2026-10-09T00:00:00Z --to 2026-10-12T00:00:00Z
```

Check `prediction-engine memecoin compare --help` for the exact flags first. Expected: four rows and the "no strategy is selected as best" note; `agent_gated_rules` shows fewer or equal positions than `new_pool_momentum`. Treat the output only as proof that the command works. Do not report profitability from it.

- [ ] **Step 4: Update the docs**

- `docs/HANDOFF.md`: add a short Spanish section "Capa de agentes (plan 1, 11-oct-2026)" under the memecoin material with: what was built (`agents.py`, `AgentGated`, `agent_gated_rules`), that the pre-registration is `docs/research/agent-loop-preregistration.md`, and that LLM backends, the live loop and cost budget are plan 2.
- `CLAUDE.md`: add one line in the memecoin section pointing to the spec, this plan and the pre-registration, and noting that `rules` is deterministic so replay stores no judgments; they are only stored for LLM providers (plan 2).
- `docs/superpowers/specs/2026-10-11-agent-loop-paper-design.md` section 3: append one sentence saying that for pure providers such as `rules` the replay recomputes the verdict instead of reading `meme_judgments`.

- [ ] **Step 5: Commit**

```bash
git add docs/HANDOFF.md CLAUDE.md docs/superpowers/specs/2026-10-11-agent-loop-paper-design.md
git commit -m "Document the agent loop rules provider and its pre-registration" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

## Self-review (done while writing)

- **Spec coverage:** §2 principle → Task 2 (`AgentGated` only reads verdicts); §3 provider interface and gating → Tasks 1–3; §4.1 `rules` → Task 1; §5 budget pre-filter and fail-closed on provider failure → Task 2 tests; §7 evaluation and pre-registration → Task 5; §8 steps 1–2 → all. Not covered on purpose: Claude backends, live loop, cost caps, social, Jev (plans 2+), and `meme_judgments` writes (only needed for non-deterministic providers).
- **Placeholders:** none. The only judgment left to the executor is the exact `compare` flag spelling, which Step 3 of Task 5 says to confirm with `--help`.
- **Type consistency:** `Verdict(rug_risk, enter)`, `ProviderError`, `JudgmentProvider.judge`, `RulesProvider`, `AgentGated(settings, provider)`, `momentum_entry_ok(snapshot, settings)` and the setting names `max_rug_risk` / `min_enter_probability` are used with the same names in every task.
- **Hand-checked values:** every `rug_risk` expectation in the tests was summed by hand from the rule weights (e.g. clean pool 0.05; liquidity 6000 → 0.30; zero liquidity → 0.55; risky replay pool 0.45 > 0.35).
