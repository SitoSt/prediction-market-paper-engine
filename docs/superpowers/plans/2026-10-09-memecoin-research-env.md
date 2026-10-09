# Meme Coin Research Environment (V1, paper) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Record public meme coin pool snapshots, replay them through a deterministic paper simulator with AMM costs and an explicit rug assumption, and report each rule-based strategy against a random-entry null baseline.

**Architecture:** A second venue package `prediction_engine.memecoin` next to the Polymarket code, sharing the SQLite `Database`, the `runs` table (`LedgerRepository.record_run/close_run`), the replay-ordering convention (receipt time, then insertion id) and the report/compare/caveat conventions. A `Collector` polls GeckoTerminal one request per cycle and stores raw pool items; `MemeEngine` feeds snapshots to a `MemeStrategy`, defers orders by `latency_seconds`, and executes them with pure constant-product quotes; reports are computed from persisted `meme_trades`. Judgments (V2 hook) are only a table, a repository, labels and calibration metrics: no model is called in V1.

**Tech Stack:** Python 3.12, asyncio, httpx, Pydantic v2, SQLite, pytest (+pytest-asyncio), ruff.

**Spec:** `docs/superpowers/specs/2026-10-09-memecoin-research-env-design.md`

## Global Constraints

- Paper only and read only: no wallets, private keys, signing, transaction sending or trading endpoints. Only public GeckoTerminal GET endpoints.
- Python 3.12+; asyncio, httpx, Pydantic, SQLite. No new runtime dependency.
- Money and quantities are `Decimal` (USD for this venue); config floats become `Decimal(str(value))`; arithmetic under a 50-digit `ROUND_HALF_EVEN` context, never the ambient context.
- Timestamps are timezone-aware UTC; naive timestamps are rejected (existing `DomainModel`).
- Determinism: the same snapshots plus the same config give the same trades. Randomness is a hash of `seed|network|pool[|timestamp]`, never `random` or the clock.
- A model never emits executable orders; strategies decide, the engine enforces limits (V2 judgments only feed strategies).
- The rug/honeypot rate is an assumption: it must appear in every report with a sensitivity table.
- No Sharpe or annualized return on small samples; always show sample size and the loss tail.
- Replay and compare never mutate the source recording (open it with `Database.open_readonly`); a replay writes a new database and refuses to overwrite one.
- GeckoTerminal limits (measured 9-oct-2026): the 4th rapid call returns 429, responses are cached 30 s, `pools/multi/{a,b,...}` returns up to 30 pools per call. The collector makes at most one request per cycle, spaces requests by `request_interval_seconds` (>= 1 s) and never samples faster than 30 s.
- `ruff check src tests` must keep exactly the 3 pre-existing warnings (`config.py` I001, `storage/database.py` I001 and UP037); add none. Commits: English, imperative, ending with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- No test touches the network.

## Review Focus

Failure modes the spec implies but no feature test would exercise by default; each has a test in the owning task:

1. The provider returns HTTP 429, a connection error, or a non-list/garbage payload: the collector counts it, backs off and keeps running (Task 9).
2. A pool item with missing/zero price, missing window, negative liquidity or no address: stored raw, never crashes parse, replay or report (Tasks 2, 7).
3. A pool with zero or tiny liquidity: buy rejected, sell yields zero, never a division by zero (Task 4).
4. A position whose pool stops being sampled, or all exits unsellable (`rug_rate = 1`): the position is marked at its last snapshot (or 0 when stuck), never lost or retried forever (Task 6).
5. A replay range with no snapshots, snapshots with identical timestamps, and malformed stored rows: the run completes with a warning, ordering is by insertion id, malformed rows are skipped (Tasks 3, 7).

---

## File Structure

```text
src/prediction_engine/config.py                  MODIFY  add MemecoinSettings, AppConfig.memecoin, [memecoin] TOML section
config/example.toml                              MODIFY  documented [memecoin] section
src/prediction_engine/storage/database.py        MODIFY  SCHEMA_VERSION 7, _migrate_v7 (meme_snapshots, meme_trades, meme_judgments)
src/prediction_engine/memecoin/__init__.py       CREATE
src/prediction_engine/memecoin/models.py         CREATE  PoolWindow, PoolSnapshot, MemeTrade, usd()
src/prediction_engine/memecoin/normalize.py      CREATE  parse_pool (GeckoTerminal item -> PoolSnapshot | None)
src/prediction_engine/memecoin/storage.py        CREATE  SnapshotRepository, TradeRepository, StoredSnapshot
src/prediction_engine/memecoin/simulator.py      CREATE  SimConfig, Quote, quote_buy, quote_sell, is_unsellable
src/prediction_engine/memecoin/strategy.py       CREATE  Enter, Exit, OpenPosition, MemeStrategy, is_eligible, exit_reason
src/prediction_engine/memecoin/strategies.py     CREATE  NewPoolMomentum, RandomEligible, NoTrade, build_strategy
src/prediction_engine/memecoin/engine.py         CREATE  MemeEngine (latency deferral, cash, positions, marks)
src/prediction_engine/memecoin/replay.py         CREATE  load_snapshots, run_replay, run_in_memory
src/prediction_engine/memecoin/reports.py        CREATE  summarize_trades, build_meme_report, rug_sensitivity
src/prediction_engine/memecoin/http.py           CREATE  JsonHttp, HttpxJsonClient, RateLimitedError
src/prediction_engine/memecoin/collector.py      CREATE  Collector
src/prediction_engine/memecoin/cli.py            CREATE  `memecoin collect|replay|report|compare`
src/prediction_engine/memecoin/labels.py         CREATE  Label, label_pool
src/prediction_engine/memecoin/judgments.py      CREATE  Judgment, JudgmentRepository
src/prediction_engine/analysis/calibration.py    CREATE  brier_score, log_loss, reliability_bins, calibration_report
src/prediction_engine/cli.py                     MODIFY  mount the `memecoin` command group
tests/memecoin_helpers.py                        CREATE  NOW, raw_item, make_snapshot
tests/test_memecoin_*.py                         CREATE  one file per task
README.md, docs/HANDOFF.md, CLAUDE.md            MODIFY  usage and state (Task 11)
```

Tests import helpers with `from memecoin_helpers import ...` (the repo already imports `test_service` the same way).

---

### Task 1: Settings and config wiring

**Files:**
- Modify: `src/prediction_engine/config.py`
- Modify: `config/example.toml`
- Test: `tests/test_memecoin_config.py`

**Interfaces:**
- Consumes: `StrictModel` in `config.py`.
- Produces: `MemecoinSettings` (all fields below) and `AppConfig.memecoin: MemecoinSettings`; `load_config` accepts a `[memecoin]` table.

- [ ] **Step 1: Write the failing test**

Create `tests/test_memecoin_config.py`:

```python
import pytest

from prediction_engine.config import AppConfig, MemecoinSettings, load_config


def test_defaults_are_conservative_paper_values():
    settings = AppConfig().memecoin
    assert settings.networks == ["solana", "base"]
    assert settings.order_usd <= settings.bankroll_usd
    assert settings.rug_rate == 0.10
    assert settings.dense_sample_seconds >= 30, "GeckoTerminal caches responses for 30 seconds"
    assert settings.request_interval_seconds >= 1


def test_toml_section_is_loaded_and_normalized(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[memecoin]\nnetworks = ["Base", " solana "]\norder_usd = 5\nrug_rate = 0.2\n')
    config = load_config(path)
    assert config.memecoin.networks == ["base", "solana"]
    assert config.memecoin.order_usd == 5
    assert config.memecoin.rug_rate == 0.2


def test_unknown_memecoin_key_is_rejected(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("[memecoin]\nmoon_factor = 3\n")
    with pytest.raises(ValueError, match="unknown key"):
        load_config(path)


@pytest.mark.parametrize(
    "overrides",
    [
        {"order_usd": 200, "bankroll_usd": 100},
        {"networks": []},
        {"networks": ["base", "BASE"]},
        {"dense_sample_seconds": 10},
        {"sparse_sample_seconds": 10},
        {"min_age_seconds": 3600, "max_age_seconds": 300},
        {"min_price_change_m5_pct": 50, "max_price_change_m5_pct": 10},
        {"rug_rate": 1.5},
    ],
)
def test_inconsistent_settings_are_rejected(overrides):
    with pytest.raises(ValueError):
        MemecoinSettings(**overrides)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_config.py -q`
Expected: FAIL with `ImportError: cannot import name 'MemecoinSettings'`

- [ ] **Step 3: Write minimal implementation**

In `src/prediction_engine/config.py`, insert before `class AppConfig(StrictModel):`:

```python
class MemecoinSettings(StrictModel):
    """Meme coin research settings. Experimental placeholders, not recommendations."""

    # collection (GeckoTerminal: one request per cycle, responses cached 30 s)
    networks: list[str] = Field(default_factory=lambda: ["solana", "base"])
    new_pools_poll_seconds: float = Field(default=60, ge=30, le=3600)
    request_interval_seconds: float = Field(default=3, ge=1, le=60)
    dense_window_seconds: int = Field(default=3600, gt=0)
    dense_sample_seconds: float = Field(default=60, ge=30)
    sparse_sample_seconds: float = Field(default=300, ge=30)
    track_max_age_seconds: int = Field(default=86400, gt=0)
    track_min_liquidity_usd: float = Field(default=2000, ge=0)
    max_tracked_pools: int = Field(default=300, gt=0)
    batch_size: int = Field(default=30, gt=0, le=30)
    # paper portfolio and simulator (USD; no EUR conversion in this venue)
    bankroll_usd: float = Field(default=100, gt=0)
    order_usd: float = Field(default=10, gt=0)
    dex_fee_rate: float = Field(default=0.005, ge=0, lt=1)
    network_fee_usd: float = Field(default=0.05, ge=0)
    max_slippage: float = Field(default=0.15, gt=0, lt=1)
    latency_seconds: float = Field(default=5, ge=0, le=600)
    rug_rate: float = Field(default=0.10, ge=0, le=1)
    seed: int = 0
    max_open_positions: int = Field(default=3, gt=0)
    # eligibility, entries and exits (NOT proven; calibrate and evaluate on disjoint periods)
    min_liquidity_usd: float = Field(default=5000, ge=0)
    min_age_seconds: int = Field(default=300, ge=0)
    max_age_seconds: int = Field(default=3600, gt=0)
    min_buy_sell_ratio: float = Field(default=1.5, gt=0)
    min_price_change_m5_pct: float = 5
    max_price_change_m5_pct: float = 200
    take_profit_pct: float = Field(default=50, gt=0)
    stop_loss_pct: float = Field(default=20, gt=0, lt=100)
    max_hold_seconds: int = Field(default=1800, gt=0)
    random_entry_probability: float = Field(default=0.02, gt=0, le=1)

    @field_validator("networks")
    @classmethod
    def validate_networks(cls, value: list[str]) -> list[str]:
        normalized = [item.strip().lower() for item in value]
        if not normalized or any(not item for item in normalized):
            raise ValueError("networks must be a non-empty list of network ids")
        if len(set(normalized)) != len(normalized):
            raise ValueError("networks must not contain duplicates")
        return normalized

    @model_validator(mode="after")
    def validate_consistency(self):
        if self.order_usd > self.bankroll_usd:
            raise ValueError("order_usd must not exceed bankroll_usd")
        if self.min_age_seconds >= self.max_age_seconds:
            raise ValueError("min_age_seconds must be below max_age_seconds")
        if self.min_price_change_m5_pct > self.max_price_change_m5_pct:
            raise ValueError("min_price_change_m5_pct must not exceed max_price_change_m5_pct")
        return self
```

Add to `AppConfig` after the `latency_ms` field:

```python
    memecoin: MemecoinSettings = Field(default_factory=MemecoinSettings)
```

In `load_config`, add to the `sections` dict (after the `"risk"` entry):

```python
        "memecoin": set(MemecoinSettings.model_fields),
```

Append to `config/example.toml`:

```toml

[memecoin]
# Experimental placeholders, not recommendations. USD amounts; paper only.
networks = ["solana", "base"]
new_pools_poll_seconds = 60
request_interval_seconds = 3        # GeckoTerminal rate-limits bursts (measured: 4th rapid call -> 429)
dense_sample_seconds = 60           # never below 30: responses are cached for 30 s
bankroll_usd = 100
order_usd = 10
dex_fee_rate = 0.005
network_fee_usd = 0.05
max_slippage = 0.15
latency_seconds = 5
rug_rate = 0.10                     # ASSUMPTION: share of entries that cannot be sold; always shown in reports
seed = 0
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_config.py tests/test_config.py -q`
Expected: PASS. Then `python3 -m pytest -q` (whole suite) must stay green; if a test snapshot of the full config fails, update only that expectation.

- [ ] **Step 5: Commit**

```bash
ruff check src tests --output-format concise | tail -3   # still exactly the 3 pre-existing warnings
git add src/prediction_engine/config.py config/example.toml tests/test_memecoin_config.py
git commit -m "Add meme coin research settings"
```

---

### Task 2: Models and GeckoTerminal normalization

**Files:**
- Create: `src/prediction_engine/memecoin/__init__.py`, `models.py`, `normalize.py`
- Create: `tests/memecoin_helpers.py`
- Test: `tests/test_memecoin_models.py`

**Interfaces:**
- Consumes: `DomainModel`, `PositiveDecimal`, `NonNegativeDecimal`, `FiniteDecimal` from `prediction_engine.domain.common`.
- Produces:
  - `usd(value: float | str) -> Decimal` (= `Decimal(str(value))`)
  - `PoolWindow(buys:int, sells:int, volume_usd, price_change_pct)`
  - `PoolSnapshot(network, pool_address, name, pool_created_at, price_usd, liquidity_usd, fdv_usd|None, windows: dict[str, PoolWindow], source, received_timestamp)` with property `age_seconds -> float`
  - `MemeTrade(trade_id, position_id, network, pool_address, side: "buy"|"sell"|"mark", status: "filled"|"rejected"|"marked", reason|None, quantity, usd_amount, price_usd|None, fee_usd, network_fee_usd, impact|None, decided_at, executed_at)` with property `cash_effect -> Decimal`
  - `parse_pool(item: object, network: str, received: datetime, source: str = "geckoterminal") -> PoolSnapshot | None`
  - Test helpers: `NOW`, `raw_item(...)`, `make_snapshot(...)`

- [ ] **Step 1: Write helpers and the failing test**

Create `tests/memecoin_helpers.py`:

```python
"""Shared builders for meme coin tests."""

from datetime import UTC, datetime, timedelta

from prediction_engine.memecoin.models import PoolSnapshot, PoolWindow
from decimal import Decimal

NOW = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
WINDOW_KEYS = ("m5", "m15", "h1", "h6", "h24")


def raw_item(
    address: str = "pool-1", *, price: str = "0.01", liquidity: str = "20000",
    created_at: str = "2026-10-09T11:50:00Z", buys: int = 10, sells: int = 2,
    change: str = "10", volume: str = "500",
) -> dict:
    """A GeckoTerminal-shaped pool item. The default pool is 10 minutes old at NOW."""
    return {
        "id": f"solana_{address}",
        "type": "pool",
        "attributes": {
            "address": address,
            "name": f"{address} / SOL",
            "base_token_price_usd": price,
            "reserve_in_usd": liquidity,
            "pool_created_at": created_at,
            "fdv_usd": "100000",
            "price_change_percentage": {key: change for key in WINDOW_KEYS},
            "transactions": {key: {"buys": buys, "sells": sells, "buyers": buys, "sellers": sells} for key in WINDOW_KEYS},
            "volume_usd": {key: volume for key in WINDOW_KEYS},
        },
    }


def make_snapshot(
    *, network: str = "solana", pool: str = "pool-1", at: float = 0, price: str = "0.01",
    liquidity: str = "20000", created_ago: float = 600, buys: int = 10, sells: int = 2, change: str = "10",
) -> PoolSnapshot:
    """A snapshot received `at` seconds after NOW for a pool created `created_ago` seconds before NOW."""
    window = PoolWindow(buys=buys, sells=sells, volume_usd=Decimal(500), price_change_pct=Decimal(change))
    return PoolSnapshot(
        network=network, pool_address=pool, name=f"{pool} / SOL",
        pool_created_at=NOW - timedelta(seconds=created_ago), price_usd=Decimal(price),
        liquidity_usd=Decimal(liquidity), fdv_usd=Decimal(100000),
        windows={"m5": window, "m15": window, "h1": window},
        source="test", received_timestamp=NOW + timedelta(seconds=at),
    )
```

Create `tests/test_memecoin_models.py`:

```python
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, make_snapshot, raw_item

from prediction_engine.memecoin.models import MemeTrade, usd
from prediction_engine.memecoin.normalize import parse_pool


def test_parse_pool_reads_the_provider_attributes():
    snapshot = parse_pool(raw_item("abc", price="0.0123", liquidity="8000.5", buys=7, sells=3, change="12.5"), "solana", NOW)
    assert snapshot is not None
    assert snapshot.network == "solana"
    assert snapshot.pool_address == "abc"
    assert snapshot.price_usd == Decimal("0.0123")
    assert snapshot.liquidity_usd == Decimal("8000.5")
    assert snapshot.windows["m5"].buys == 7
    assert snapshot.windows["m5"].sells == 3
    assert snapshot.windows["m5"].price_change_pct == Decimal("12.5")
    assert snapshot.received_timestamp == NOW
    assert snapshot.age_seconds == 600


@pytest.mark.parametrize(
    "mutate",
    [
        lambda item: item["attributes"].pop("base_token_price_usd"),
        lambda item: item["attributes"].update(base_token_price_usd="0"),
        lambda item: item["attributes"].update(base_token_price_usd="not-a-number"),
        lambda item: item["attributes"].update(base_token_price_usd="NaN"),
        lambda item: item["attributes"].update(reserve_in_usd="-1"),
        lambda item: item["attributes"].pop("reserve_in_usd"),
        lambda item: item["attributes"].pop("address"),
        lambda item: item["attributes"].update(pool_created_at="yesterday"),
        lambda item: item["attributes"]["transactions"].pop("m5"),
        lambda item: item["attributes"]["volume_usd"].update(m5=None),
        lambda item: item.pop("attributes"),
    ],
)
def test_malformed_items_return_none_instead_of_raising(mutate):
    item = raw_item()
    mutate(item)
    assert parse_pool(item, "solana", NOW) is None


@pytest.mark.parametrize("item", [None, [], "pool", 7])
def test_non_dict_items_return_none(item):
    assert parse_pool(item, "solana", NOW) is None


def test_missing_fdv_is_allowed():
    item = raw_item()
    item["attributes"]["fdv_usd"] = None
    snapshot = parse_pool(item, "solana", NOW)
    assert snapshot is not None and snapshot.fdv_usd is None


def test_naive_received_timestamp_is_rejected():
    from datetime import datetime

    assert parse_pool(raw_item(), "solana", datetime(2026, 10, 9, 12, 0)) is None


def test_usd_converts_floats_without_binary_noise():
    assert usd(0.1) == Decimal("0.1")
    assert usd("5") == Decimal(5)


def trade(**overrides):
    fields = {
        "trade_id": "t1", "position_id": "p1", "network": "solana", "pool_address": "x", "side": "buy",
        "status": "filled", "quantity": Decimal(100), "usd_amount": Decimal(10), "price_usd": Decimal("0.1"),
        "fee_usd": Decimal("0.05"), "network_fee_usd": Decimal("0.05"), "decided_at": NOW,
        "executed_at": NOW + timedelta(seconds=5),
    }
    fields.update(overrides)
    return MemeTrade(**fields)


def test_cash_effect_by_side_and_status():
    assert trade().cash_effect == Decimal("-10.05")
    assert trade(side="sell", usd_amount=Decimal(12)).cash_effect == Decimal("11.95")
    assert trade(side="mark", status="marked", usd_amount=Decimal(3)).cash_effect == Decimal("2.95")
    assert trade(status="rejected", reason="slippage").cash_effect == Decimal(0)


def test_snapshot_age_grows_with_receipt_time():
    assert make_snapshot(at=60, created_ago=600).age_seconds == 660
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_models.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'prediction_engine.memecoin'`

- [ ] **Step 3: Write minimal implementation**

Create `src/prediction_engine/memecoin/__init__.py`:

```python
"""Meme coin pool research: recording, deterministic paper simulation, reports (paper only)."""
```

Create `src/prediction_engine/memecoin/models.py`:

```python
"""Validated meme coin models. Money is USD `Decimal`; timestamps are timezone-aware UTC."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field

from prediction_engine.domain.common import DomainModel, FiniteDecimal, NonNegativeDecimal, PositiveDecimal

ZERO = Decimal(0)


def usd(value: float | str) -> Decimal:
    """Config floats become fixed Decimals; no binary float noise enters money arithmetic."""
    return Decimal(str(value))


class PoolWindow(DomainModel):
    buys: int = Field(ge=0)
    sells: int = Field(ge=0)
    volume_usd: NonNegativeDecimal
    price_change_pct: FiniteDecimal


class PoolSnapshot(DomainModel):
    """One observation of a pool, containing only what was known at `received_timestamp`."""

    network: str = Field(min_length=1)
    pool_address: str = Field(min_length=1)
    name: str
    pool_created_at: datetime
    price_usd: PositiveDecimal
    liquidity_usd: NonNegativeDecimal
    fdv_usd: NonNegativeDecimal | None = None
    windows: dict[str, PoolWindow]
    source: str = Field(min_length=1)
    received_timestamp: datetime

    @property
    def age_seconds(self) -> float:
        return (self.received_timestamp - self.pool_created_at).total_seconds()


class MemeTrade(DomainModel):
    """One simulated order outcome, or an end-of-run mark of a position still held.

    `usd_amount`: buy = USD spent on the swap (DEX fee included); sell = net USD received;
    mark = net USD the position would fetch if sold at the last snapshot (0 when unsellable).
    """

    trade_id: str = Field(min_length=1)
    position_id: str = Field(min_length=1)
    network: str = Field(min_length=1)
    pool_address: str = Field(min_length=1)
    side: Literal["buy", "sell", "mark"]
    status: Literal["filled", "rejected", "marked"]
    reason: str | None = None
    quantity: NonNegativeDecimal
    usd_amount: NonNegativeDecimal
    price_usd: NonNegativeDecimal | None = None
    fee_usd: NonNegativeDecimal = ZERO
    network_fee_usd: NonNegativeDecimal = ZERO
    impact: NonNegativeDecimal | None = None
    decided_at: datetime
    executed_at: datetime

    @property
    def cash_effect(self) -> Decimal:
        if self.status == "rejected":
            return ZERO
        if self.side == "buy":
            return -(self.usd_amount + self.network_fee_usd)
        return self.usd_amount - self.network_fee_usd
```

Create `src/prediction_engine/memecoin/normalize.py`:

```python
"""Turn a GeckoTerminal pool item into a validated `PoolSnapshot`, or None when it is unusable."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from .models import PoolSnapshot, PoolWindow

SOURCE = "geckoterminal"
WINDOWS = ("m5", "m15", "h1")


def _decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _window(attributes: dict, key: str) -> PoolWindow | None:
    transactions = (attributes.get("transactions") or {}).get(key)
    volume = _decimal((attributes.get("volume_usd") or {}).get(key))
    change = _decimal((attributes.get("price_change_percentage") or {}).get(key))
    if not isinstance(transactions, dict) or volume is None or volume < 0 or change is None:
        return None
    try:
        return PoolWindow(
            buys=int(transactions["buys"]), sells=int(transactions["sells"]), volume_usd=volume, price_change_pct=change,
        )
    except (KeyError, TypeError, ValueError):
        return None


def parse_pool(item: object, network: str, received: datetime, source: str = SOURCE) -> PoolSnapshot | None:
    """Return a snapshot, or None for any malformed item. Never raises."""
    if not isinstance(item, dict):
        return None
    attributes = item.get("attributes")
    if not isinstance(attributes, dict):
        return None
    address = attributes.get("address")
    created = attributes.get("pool_created_at")
    price = _decimal(attributes.get("base_token_price_usd"))
    liquidity = _decimal(attributes.get("reserve_in_usd"))
    if not isinstance(address, str) or not address or not isinstance(created, str):
        return None
    if price is None or price <= 0 or liquidity is None or liquidity < 0:
        return None
    try:
        created_at = datetime.fromisoformat(created)
    except ValueError:
        return None
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    windows: dict[str, PoolWindow] = {}
    for key in WINDOWS:
        window = _window(attributes, key)
        if window is None:
            return None
        windows[key] = window
    fdv = _decimal(attributes.get("fdv_usd"))
    try:
        return PoolSnapshot(
            network=network, pool_address=address, name=str(attributes.get("name") or address),
            pool_created_at=created_at, price_usd=price, liquidity_usd=liquidity,
            fdv_usd=fdv if fdv is not None and fdv >= 0 else None, windows=windows,
            source=source, received_timestamp=received,
        )
    except ValueError:
        return None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_models.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin tests/memecoin_helpers.py tests/test_memecoin_models.py
git commit -m "Add meme coin pool models and GeckoTerminal normalization"
```

---

### Task 3: Storage (migration v7, snapshot and trade repositories)

**Files:**
- Modify: `src/prediction_engine/storage/database.py`
- Modify: `tests/test_storage.py` (version numbers only)
- Create: `src/prediction_engine/memecoin/storage.py`
- Test: `tests/test_memecoin_storage.py`

**Interfaces:**
- Consumes: `Database` (`.connection`, `Database.open`), `MemeTrade`.
- Produces:
  - tables `meme_snapshots`, `meme_trades`, `meme_judgments` (schema v7); `SCHEMA_VERSION = 7`
  - `StoredSnapshot(snapshot_id: int, network: str, pool_address: str, source: str, received: datetime, raw: dict)` (NamedTuple)
  - `SnapshotRepository(database)`: `append(network, pool_address, source, received, raw) -> int`; `iter_range(start, end) -> Iterator[StoredSnapshot]` (ordered by `received_timestamp`, then `snapshot_id`); `for_pool(network, pool_address) -> list[StoredSnapshot]` (same ordering)
  - `TradeRepository(database)`: `record(run_id, trade) -> None`; `list(run_id) -> list[MemeTrade]` (insertion order)

- [ ] **Step 1: Write the failing test**

Create `tests/test_memecoin_storage.py`:

```python
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, raw_item
from test_memecoin_models import trade

from prediction_engine.memecoin.storage import SnapshotRepository, TradeRepository
from prediction_engine.storage import Database
from prediction_engine.storage.database import SCHEMA_VERSION


@pytest.fixture
def database(tmp_path):
    db = Database.open(tmp_path / "m.db")
    yield db
    db.close()


def test_schema_is_v7_with_meme_tables(tmp_path):
    db = Database.open(tmp_path / "m.db")
    assert SCHEMA_VERSION == 7 and db.schema_version == 7
    assert {"meme_snapshots", "meme_trades", "meme_judgments"} <= db.table_names()
    db.close()


def test_v7_migration_is_idempotent_when_rerun(tmp_path):
    db = Database.open(tmp_path / "m.db")
    db.connection.execute("DELETE FROM schema_migrations WHERE version = 7")
    db.close()
    reopened = Database.open(tmp_path / "m.db")
    assert reopened.schema_version == 7
    reopened.close()


def test_snapshots_come_back_in_receipt_then_insertion_order(database):
    repo = SnapshotRepository(database)
    later = repo.append("solana", "a", "gt", NOW + timedelta(seconds=10), raw_item("a"))
    first = repo.append("solana", "b", "gt", NOW, raw_item("b"))
    tie_one = repo.append("solana", "c", "gt", NOW + timedelta(seconds=5), raw_item("c"))
    tie_two = repo.append("solana", "d", "gt", NOW + timedelta(seconds=5), raw_item("d"))

    stored = list(repo.iter_range(NOW, NOW + timedelta(seconds=60)))

    assert [item.snapshot_id for item in stored] == [first, tie_one, tie_two, later]
    assert stored[0].raw["attributes"]["address"] == "b"
    assert stored[0].received == NOW


def test_iter_range_is_inclusive_and_empty_ranges_are_fine(database):
    repo = SnapshotRepository(database)
    repo.append("solana", "a", "gt", NOW, raw_item("a"))
    assert len(list(repo.iter_range(NOW, NOW))) == 1
    assert list(repo.iter_range(NOW + timedelta(seconds=1), NOW + timedelta(seconds=9))) == []


def test_for_pool_returns_only_that_pool_in_order(database):
    repo = SnapshotRepository(database)
    repo.append("solana", "a", "gt", NOW + timedelta(seconds=2), raw_item("a"))
    repo.append("solana", "b", "gt", NOW + timedelta(seconds=1), raw_item("b"))
    repo.append("solana", "a", "gt", NOW, raw_item("a"))
    assert [item.received for item in repo.for_pool("solana", "a")] == [NOW, NOW + timedelta(seconds=2)]


def test_trades_round_trip_with_exact_decimals_and_insertion_order(database):
    repo = TradeRepository(database)
    buy = trade(trade_id="t1", usd_amount=Decimal("10.123456789"), impact=Decimal("0.00995"))
    rejected = trade(trade_id="t2", status="rejected", reason="slippage", quantity=Decimal(0), price_usd=None)
    repo.record("run-1", buy)
    repo.record("run-1", rejected)
    repo.record("other", trade(trade_id="t1"))

    assert repo.list("run-1") == [buy, rejected]
    assert repo.list("missing") == []


def test_duplicate_trade_id_in_a_run_is_rejected(database):
    repo = TradeRepository(database)
    repo.record("run-1", trade(trade_id="t1"))
    with pytest.raises(Exception, match="UNIQUE|constraint"):
        repo.record("run-1", trade(trade_id="t1"))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_storage.py -q`
Expected: FAIL (`assert SCHEMA_VERSION == 7` / module not found)

- [ ] **Step 3: Write minimal implementation**

In `src/prediction_engine/storage/database.py`: change `SCHEMA_VERSION = 6` to `SCHEMA_VERSION = 7`; in `_migrate`, replace

```python
            current = 5
        if current == 5:
            self._migrate_v6()
```

with

```python
            current = 5
        if current == 5:
            self._migrate_v6()
            current = 6
        if current == 6:
            self._migrate_v7()
```

and add before `@property def schema_version`:

```python
    def _migrate_v7(self) -> None:
        """Meme coin research tables. `IF NOT EXISTS` keeps the step re-runnable (migration tests rewind history)."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS meme_snapshots (
                    snapshot_id INTEGER PRIMARY KEY,
                    network TEXT NOT NULL,
                    pool_address TEXT NOT NULL,
                    source TEXT NOT NULL,
                    received_timestamp TEXT NOT NULL,
                    raw_json TEXT NOT NULL
                )"""
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS meme_snapshots_time_idx ON meme_snapshots(received_timestamp, snapshot_id)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS meme_snapshots_pool_idx ON meme_snapshots(network, pool_address, received_timestamp)"
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS meme_trades (
                    row_id INTEGER PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    trade_id TEXT NOT NULL,
                    trade_json TEXT NOT NULL,
                    UNIQUE(run_id, trade_id)
                )"""
            )
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS meme_judgments (
                    judgment_id INTEGER PRIMARY KEY,
                    snapshot_id INTEGER NOT NULL REFERENCES meme_snapshots(snapshot_id),
                    model TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    state_hash TEXT NOT NULL,
                    judgment_json TEXT NOT NULL,
                    computed_at TEXT NOT NULL
                )"""
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS meme_judgments_model_idx ON meme_judgments(model, model_version, snapshot_id)"
            )
            self.connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (7, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

```

Update existing version expectations:

```bash
sed -i '' 's/schema_version == 6/schema_version == 7/; s/\[1, 2, 3, 4, 5, 6\]/[1, 2, 3, 4, 5, 6, 7]/' tests/test_storage.py
grep -rn "schema_version ==\|\[1, 2, 3, 4, 5" tests | grep -v "== 7\|, 7\]"
```

The grep must print nothing; fix any other hard-coded `6` it reveals.

Create `src/prediction_engine/memecoin/storage.py`:

```python
"""Persistence for raw pool snapshots and simulated trades."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import NamedTuple

from prediction_engine.storage import Database

from .models import MemeTrade


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class StoredSnapshot(NamedTuple):
    snapshot_id: int
    network: str
    pool_address: str
    source: str
    received: datetime
    raw: dict


def _stored(row) -> StoredSnapshot:
    return StoredSnapshot(
        snapshot_id=row["snapshot_id"], network=row["network"], pool_address=row["pool_address"],
        source=row["source"], received=datetime.fromisoformat(row["received_timestamp"]),
        raw=json.loads(row["raw_json"]),
    )


class SnapshotRepository:
    """Append-only raw pool items. Replay order: receipt time, then insertion id."""

    def __init__(self, database: Database):
        self.database = database

    def append(self, network: str, pool_address: str, source: str, received: datetime, raw: dict) -> int:
        cursor = self.database.connection.execute(
            """INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json)
               VALUES (?, ?, ?, ?, ?)""",
            (network, pool_address, source, _timestamp(received), json.dumps(raw, separators=(",", ":"), sort_keys=True)),
        )
        return int(cursor.lastrowid)

    def iter_range(self, start: datetime, end: datetime) -> Iterator[StoredSnapshot]:
        rows = self.database.connection.execute(
            """SELECT * FROM meme_snapshots WHERE received_timestamp >= ? AND received_timestamp <= ?
               ORDER BY received_timestamp, snapshot_id""",
            (_timestamp(start), _timestamp(end)),
        )
        for row in rows:
            yield _stored(row)

    def for_pool(self, network: str, pool_address: str) -> list[StoredSnapshot]:
        rows = self.database.connection.execute(
            """SELECT * FROM meme_snapshots WHERE network = ? AND pool_address = ?
               ORDER BY received_timestamp, snapshot_id""",
            (network, pool_address),
        )
        return [_stored(row) for row in rows]


class TradeRepository:
    def __init__(self, database: Database):
        self.database = database

    def record(self, run_id: str, trade: MemeTrade) -> None:
        self.database.connection.execute(
            "INSERT INTO meme_trades(run_id, trade_id, trade_json) VALUES (?, ?, ?)",
            (run_id, trade.trade_id, trade.model_dump_json()),
        )

    def list(self, run_id: str) -> list[MemeTrade]:
        rows = self.database.connection.execute(
            "SELECT trade_json FROM meme_trades WHERE run_id = ? ORDER BY row_id", (run_id,)
        )
        return [MemeTrade.model_validate_json(row["trade_json"]) for row in rows]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_storage.py tests/test_storage.py -q` then `python3 -m pytest -q`
Expected: PASS (whole suite green)

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/storage/database.py src/prediction_engine/memecoin/storage.py tests/test_storage.py tests/test_memecoin_storage.py
git commit -m "Add meme coin storage schema v7 and repositories"
```

---

### Task 4: Pool simulator (pure functions)

**Files:**
- Create: `src/prediction_engine/memecoin/simulator.py`
- Test: `tests/test_memecoin_simulator.py`

**Interfaces:**
- Consumes: `PoolSnapshot`, `usd`, `MemecoinSettings`.
- Produces:
  - `SimConfig(dex_fee_rate, network_fee_usd, max_slippage, rug_rate: Decimal, seed: int)` with `SimConfig.from_settings(settings)`
  - `Quote(accepted: bool, reason: str | None, quantity: Decimal, usd_amount: Decimal, price_usd: Decimal | None, fee_usd: Decimal, network_fee_usd: Decimal, impact: Decimal | None)`
  - `quote_buy(snapshot, usd_spend: Decimal, cfg) -> Quote` (reject reasons `"no_liquidity"`, `"slippage"`)
  - `quote_sell(snapshot, tokens: Decimal, cfg) -> Quote` (never rejects; zero liquidity yields `usd_amount == 0`)
  - `is_unsellable(network: str, pool_address: str, cfg) -> bool`

Model (all assumptions are reported): quote reserve `Q = liquidity_usd / 2`; base reserve `B = Q / price_usd`; each order is quoted against its snapshot alone. Buy: DEX fee on the input (`fee = usd * rate`, `swap_in = usd - fee`), `tokens = B * swap_in / (Q + swap_in)`, `impact = swap_in / Q`, rejected when `impact > max_slippage`. Sell: `gross = Q * t / (B + t)`, fee on the output (`fee = gross * rate`), `impact = t / (B + t)`; exits are never rejected for slippage (a trader would raise tolerance).

- [ ] **Step 1: Write the failing test**

Create `tests/test_memecoin_simulator.py`:

```python
from decimal import Decimal

import pytest
from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.simulator import SimConfig, is_unsellable, quote_buy, quote_sell


def cfg(**overrides):
    fields = {
        "dex_fee_rate": Decimal("0.005"), "network_fee_usd": Decimal("0.05"),
        "max_slippage": Decimal("0.15"), "rug_rate": Decimal(0), "seed": 0,
    }
    fields.update(overrides)
    return SimConfig(**fields)


def close(a, b, tolerance="1e-9"):
    return abs(Decimal(a) - Decimal(b)) < Decimal(tolerance)


def test_buy_matches_the_hand_calculation():
    # liquidity 2000 -> Q = 1000; price 0.01 -> B = 100000; spend 10 -> fee 0.05, swap_in 9.95
    quote = quote_buy(make_snapshot(liquidity="2000", price="0.01"), Decimal(10), cfg())
    assert quote.accepted and quote.reason is None
    assert quote.fee_usd == Decimal("0.05")
    assert quote.network_fee_usd == Decimal("0.05")
    assert quote.usd_amount == Decimal(10)
    assert quote.impact == Decimal("0.00995")
    assert close(quote.quantity, "985.1973", "0.001")        # 100000 * 9.95 / 1009.95
    assert close(quote.price_usd, "0.0100995", "1e-12")      # (Q + swap_in) / B


def test_buy_over_the_slippage_tolerance_is_rejected():
    quote = quote_buy(make_snapshot(liquidity="2000"), Decimal(400), cfg())   # impact 398 / 1000
    assert not quote.accepted and quote.reason == "slippage"
    assert quote.quantity == 0 and quote.impact == Decimal("0.398")


def test_buy_at_exactly_the_tolerance_is_accepted():
    # swap_in = 150 * (1 - 0) -> impact 0.15 with zero fee and Q = 1000
    quote = quote_buy(make_snapshot(liquidity="2000"), Decimal(150), cfg(dex_fee_rate=Decimal(0)))
    assert quote.accepted and quote.impact == Decimal("0.15")


def test_zero_liquidity_never_divides_by_zero():
    snapshot = make_snapshot(liquidity="0")
    assert quote_buy(snapshot, Decimal(10), cfg()).reason == "no_liquidity"
    sell = quote_sell(snapshot, Decimal(1000), cfg())
    assert sell.accepted and sell.usd_amount == 0 and sell.impact == 1


def test_non_positive_orders_are_rejected():
    assert quote_buy(make_snapshot(), Decimal(0), cfg()).reason == "no_liquidity"


def test_sell_matches_the_hand_calculation():
    # Q = 1000, B = 100000, sell 1000 tokens: gross = 1000*1000/101000 = 9.90099..., fee 0.5% of gross
    quote = quote_sell(make_snapshot(liquidity="2000", price="0.01"), Decimal(1000), cfg())
    assert quote.accepted
    assert close(quote.fee_usd, "0.0495049505", "1e-9")
    assert close(quote.usd_amount, "9.8514851485", "1e-9")
    assert close(quote.impact, Decimal(1000) / Decimal(101000))
    assert close(quote.price_usd, "0.00990099", "1e-8")


def test_sell_is_never_rejected_for_slippage_even_in_a_thin_pool():
    quote = quote_sell(make_snapshot(liquidity="20", price="0.01"), Decimal(1_000_000), cfg())
    assert quote.accepted and quote.impact > Decimal("0.9")
    assert 0 <= quote.usd_amount < Decimal("10")


def test_quotes_ignore_the_ambient_decimal_context():
    import decimal

    with decimal.localcontext() as ambient:
        ambient.prec = 3
        quote = quote_buy(make_snapshot(liquidity="2000"), Decimal(10), cfg())
    assert quote.impact == Decimal("0.00995")


def test_unsellable_assignment_is_deterministic_and_respects_the_extremes():
    assert not any(is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal(0))) for i in range(200))
    assert all(is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal(1))) for i in range(200))
    first = [is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal("0.3"), seed=7)) for i in range(50)]
    again = [is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal("0.3"), seed=7)) for i in range(50)]
    assert first == again
    other_seed = [is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal("0.3"), seed=8)) for i in range(50)]
    assert first != other_seed


def test_unsellable_share_tracks_the_configured_rate():
    flags = [is_unsellable("base", f"pool-{i}", cfg(rug_rate=Decimal("0.1"))) for i in range(3000)]
    assert 0.07 < sum(flags) / len(flags) < 0.13


def test_sim_config_from_settings_converts_floats_exactly():
    config = SimConfig.from_settings(MemecoinSettings(dex_fee_rate=0.003, rug_rate=0.2, seed=5))
    assert config.dex_fee_rate == Decimal("0.003") and config.rug_rate == Decimal("0.2") and config.seed == 5


@pytest.mark.parametrize("liquidity", ["1", "1e-9", "1000000000000"])
def test_extreme_liquidity_values_are_handled(liquidity):
    snapshot = make_snapshot(liquidity=liquidity)
    quote_buy(snapshot, Decimal(10), cfg())
    quote_sell(snapshot, Decimal(10), cfg())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_simulator.py -q`
Expected: FAIL with `ModuleNotFoundError ... simulator`

- [ ] **Step 3: Write minimal implementation**

Create `src/prediction_engine/memecoin/simulator.py`:

```python
"""Deterministic constant-product execution for paper meme coin trades.

Assumptions (reported with every result): the quote-side reserve is half the pool's USD liquidity
and the base reserve follows from the spot price; every order is quoted against its own snapshot
(no reserve carry-over between orders); the DEX fee is charged on the input for buys and on the
output for sells; sells are never rejected for slippage. A snapshot cannot reveal a honeypot, so
`is_unsellable` assigns it from a configured rate with a hash of the seed and pool id.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext

from prediction_engine.config import MemecoinSettings

from .models import PoolSnapshot, usd

CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)
ZERO = Decimal(0)
ONE = Decimal(1)
TWO = Decimal(2)


@dataclass(frozen=True)
class SimConfig:
    dex_fee_rate: Decimal
    network_fee_usd: Decimal
    max_slippage: Decimal
    rug_rate: Decimal
    seed: int

    @classmethod
    def from_settings(cls, settings: MemecoinSettings) -> SimConfig:
        return cls(
            dex_fee_rate=usd(settings.dex_fee_rate), network_fee_usd=usd(settings.network_fee_usd),
            max_slippage=usd(settings.max_slippage), rug_rate=usd(settings.rug_rate), seed=settings.seed,
        )


@dataclass(frozen=True)
class Quote:
    accepted: bool
    reason: str | None
    quantity: Decimal
    usd_amount: Decimal
    price_usd: Decimal | None
    fee_usd: Decimal
    network_fee_usd: Decimal
    impact: Decimal | None


def _rejected(reason: str, usd_amount: Decimal, impact: Decimal | None = None) -> Quote:
    return Quote(False, reason, ZERO, usd_amount, None, ZERO, ZERO, impact)


def quote_buy(snapshot: PoolSnapshot, usd_spend: Decimal, cfg: SimConfig) -> Quote:
    with localcontext(CONTEXT):
        quote_reserve = snapshot.liquidity_usd / TWO
        if quote_reserve <= 0 or usd_spend <= 0:
            return _rejected("no_liquidity", usd_spend)
        base_reserve = quote_reserve / snapshot.price_usd
        fee = usd_spend * cfg.dex_fee_rate
        swap_in = usd_spend - fee
        impact = swap_in / quote_reserve
        if impact > cfg.max_slippage:
            return _rejected("slippage", usd_spend, impact)
        tokens = base_reserve * swap_in / (quote_reserve + swap_in)
        return Quote(True, None, tokens, usd_spend, swap_in / tokens, fee, cfg.network_fee_usd, impact)


def quote_sell(snapshot: PoolSnapshot, tokens: Decimal, cfg: SimConfig) -> Quote:
    with localcontext(CONTEXT):
        quote_reserve = snapshot.liquidity_usd / TWO
        if tokens <= 0:
            return _rejected("no_liquidity", ZERO)
        if quote_reserve <= 0:
            return Quote(True, None, tokens, ZERO, ZERO, ZERO, cfg.network_fee_usd, ONE)
        base_reserve = quote_reserve / snapshot.price_usd
        gross = quote_reserve * tokens / (base_reserve + tokens)
        fee = gross * cfg.dex_fee_rate
        impact = tokens / (base_reserve + tokens)
        return Quote(True, None, tokens, gross - fee, gross / tokens, fee, cfg.network_fee_usd, impact)


def is_unsellable(network: str, pool_address: str, cfg: SimConfig) -> bool:
    """Deterministic honeypot/rug assignment: the same seed and pool always give the same answer."""
    digest = hashlib.sha256(f"{cfg.seed}|{network}|{pool_address}".encode()).hexdigest()
    draw = Decimal(int(digest[:8], 16)) / Decimal(2**32)
    return draw < cfg.rug_rate
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_simulator.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/simulator.py tests/test_memecoin_simulator.py
git commit -m "Add constant-product pool simulator for meme coin paper trades"
```

---

### Task 5: Strategy interface and reference strategies

**Files:**
- Create: `src/prediction_engine/memecoin/strategy.py`, `src/prediction_engine/memecoin/strategies.py`
- Test: `tests/test_memecoin_strategies.py`

**Interfaces:**
- Consumes: `PoolSnapshot`, `MemecoinSettings`, `usd`.
- Produces:
  - `Enter(usd: Decimal, reason: str = "entry")`, `Exit(position_id: str, reason: str)`; `Action = Enter | Exit`
  - `OpenPosition(position_id, network, pool_address, quantity, cost_usd, entry_price_usd, opened_at, exit_pending=False)` (frozen dataclass)
  - `MemeStrategy` Protocol: attributes `name: str`, `version: str`; `on_snapshot(snapshot, positions: Sequence[OpenPosition]) -> list[Action]` (positions = the open positions in this snapshot's pool only)
  - `is_eligible(snapshot, settings) -> bool`; `exit_reason(position, snapshot, settings) -> str | None`; `exit_actions(positions, snapshot, settings) -> list[Exit]`
  - `NewPoolMomentum(settings)`, `RandomEligible(settings)`, `NoTrade(settings)`; `build_strategy(name, settings) -> MemeStrategy`; `STRATEGY_NAMES: tuple[str, ...]`

- [ ] **Step 1: Write the failing test**

Create `tests/test_memecoin_strategies.py`:

```python
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.strategies import STRATEGY_NAMES, NewPoolMomentum, NoTrade, RandomEligible, build_strategy
from prediction_engine.memecoin.strategy import Enter, Exit, OpenPosition, exit_reason, is_eligible

S = MemecoinSettings()


def position(entry="0.01", opened_at=NOW, exit_pending=False):
    return OpenPosition(
        position_id="p1", network="solana", pool_address="pool-1", quantity=Decimal(1000),
        cost_usd=Decimal(10), entry_price_usd=Decimal(entry), opened_at=opened_at, exit_pending=exit_pending,
    )


def test_eligibility_boundaries_are_inclusive():
    assert is_eligible(make_snapshot(liquidity="5000", created_ago=300), S)
    assert is_eligible(make_snapshot(liquidity="5000", created_ago=3600), S)
    assert not is_eligible(make_snapshot(liquidity="4999.99", created_ago=600), S)
    assert not is_eligible(make_snapshot(liquidity="9000", created_ago=299), S)
    assert not is_eligible(make_snapshot(liquidity="9000", created_ago=3601), S)


def test_momentum_enters_on_buy_pressure_inside_the_price_band():
    actions = NewPoolMomentum(S).on_snapshot(make_snapshot(buys=9, sells=3, change="10"), [])
    assert actions == [Enter(Decimal(10), "momentum")]


@pytest.mark.parametrize(
    "overrides",
    [
        {"buys": 4, "sells": 3},          # ratio 1.33 < 1.5
        {"change": "4.9"},                 # below the band
        {"change": "200.1"},               # above the band
        {"liquidity": "100"},              # ineligible pool
        {"created_ago": 60},               # too young
    ],
)
def test_momentum_stays_out_when_a_condition_fails(overrides):
    fields = {"buys": 9, "sells": 3, "change": "10"} | overrides
    assert NewPoolMomentum(S).on_snapshot(make_snapshot(**fields), []) == []


def test_momentum_treats_zero_sells_as_one():
    assert NewPoolMomentum(S).on_snapshot(make_snapshot(buys=2, sells=0, change="10"), []) == [Enter(Decimal(10), "momentum")]
    assert NewPoolMomentum(S).on_snapshot(make_snapshot(buys=1, sells=0, change="10"), []) == []


def test_no_new_entry_while_a_position_is_held_in_the_pool():
    assert NewPoolMomentum(S).on_snapshot(make_snapshot(buys=9, sells=3), [position()]) == []


def test_exit_reasons():
    assert exit_reason(position("0.01"), make_snapshot(price="0.015"), S) == "take_profit"
    assert exit_reason(position("0.01"), make_snapshot(price="0.008"), S) == "stop_loss"
    assert exit_reason(position("0.01"), make_snapshot(price="0.0101", at=1800), S) == "max_hold"
    assert exit_reason(position("0.01"), make_snapshot(price="0.0101", at=1799), S) is None


def test_exit_is_requested_once_and_not_while_pending():
    strategy = NewPoolMomentum(S)
    snap = make_snapshot(price="0.02")
    assert strategy.on_snapshot(snap, [position()]) == [Exit("p1", "take_profit")]
    assert strategy.on_snapshot(snap, [position(exit_pending=True)]) == []


def test_random_eligible_is_deterministic_and_close_to_the_configured_probability():
    settings = MemecoinSettings(random_entry_probability=0.2, seed=3)
    strategy = RandomEligible(settings)
    hits = [bool(strategy.on_snapshot(make_snapshot(pool=f"p{i}"), [])) for i in range(2000)]
    again = [bool(RandomEligible(settings).on_snapshot(make_snapshot(pool=f"p{i}"), [])) for i in range(2000)]
    assert hits == again
    assert 0.16 < sum(hits) / len(hits) < 0.24


def test_random_eligible_ignores_ineligible_pools_and_shares_the_exits():
    strategy = RandomEligible(MemecoinSettings(random_entry_probability=1.0))
    assert strategy.on_snapshot(make_snapshot(liquidity="10"), []) == []
    assert strategy.on_snapshot(make_snapshot(), []) == [Enter(Decimal(10), "random")]
    assert strategy.on_snapshot(make_snapshot(price="0.02"), [position()]) == [Exit("p1", "take_profit")]


def test_random_draw_changes_with_the_snapshot_time():
    strategy = RandomEligible(MemecoinSettings(random_entry_probability=0.5))
    draws = [bool(strategy.on_snapshot(make_snapshot(at=i), [])) for i in range(200)]
    assert 0 < sum(draws) < 200


def test_no_trade_never_acts():
    assert NoTrade(S).on_snapshot(make_snapshot(buys=50, sells=0), []) == []
    assert NoTrade(S).on_snapshot(make_snapshot(price="0.5"), [position()]) == []


def test_registry():
    assert set(STRATEGY_NAMES) == {"new_pool_momentum", "random_eligible", "no_trade"}
    for name in STRATEGY_NAMES:
        strategy = build_strategy(name, S)
        assert strategy.name == name and strategy.version
    with pytest.raises(ValueError, match="unknown meme coin strategy"):
        build_strategy("moon", S)


def test_hold_time_uses_snapshot_receipt_time_not_the_wall_clock():
    opened = NOW - timedelta(days=30)
    assert exit_reason(position(opened_at=opened), make_snapshot(price="0.0101"), S) == "max_hold"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_strategies.py -q`
Expected: FAIL with `ModuleNotFoundError ... strategies`

- [ ] **Step 3: Write minimal implementation**

Create `src/prediction_engine/memecoin/strategy.py`:

```python
"""Strategy contract and the rules every reference strategy shares (eligibility and exits)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from prediction_engine.config import MemecoinSettings

from .models import PoolSnapshot, usd


@dataclass(frozen=True)
class Enter:
    usd: Decimal
    reason: str = "entry"


@dataclass(frozen=True)
class Exit:
    position_id: str
    reason: str


Action = Enter | Exit


@dataclass(frozen=True)
class OpenPosition:
    position_id: str
    network: str
    pool_address: str
    quantity: Decimal
    cost_usd: Decimal
    entry_price_usd: Decimal
    opened_at: datetime
    exit_pending: bool = False


class MemeStrategy(Protocol):
    """Deterministic strategy. It sees one snapshot and the positions held in that snapshot's pool."""

    name: str
    version: str

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]: ...


def is_eligible(snapshot: PoolSnapshot, settings: MemecoinSettings) -> bool:
    return (
        snapshot.liquidity_usd >= usd(settings.min_liquidity_usd)
        and settings.min_age_seconds <= snapshot.age_seconds <= settings.max_age_seconds
    )


def exit_reason(position: OpenPosition, snapshot: PoolSnapshot, settings: MemecoinSettings) -> str | None:
    """Spot-price exit rules shared by every strategy so comparisons isolate the entry rule."""
    change_pct = (snapshot.price_usd / position.entry_price_usd - 1) * 100
    if change_pct >= usd(settings.take_profit_pct):
        return "take_profit"
    if change_pct <= -usd(settings.stop_loss_pct):
        return "stop_loss"
    if (snapshot.received_timestamp - position.opened_at).total_seconds() >= settings.max_hold_seconds:
        return "max_hold"
    return None


def exit_actions(positions: Sequence[OpenPosition], snapshot: PoolSnapshot, settings: MemecoinSettings) -> list[Exit]:
    actions: list[Exit] = []
    for position in positions:
        if position.exit_pending:
            continue
        reason = exit_reason(position, snapshot, settings)
        if reason is not None:
            actions.append(Exit(position.position_id, reason))
    return actions
```

Create `src/prediction_engine/memecoin/strategies.py`:

```python
"""Reference strategies. Experimental baselines, not recommendations: `random_eligible` is the null."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from decimal import Decimal

from prediction_engine.config import MemecoinSettings

from .models import PoolSnapshot, usd
from .strategy import Action, Enter, MemeStrategy, OpenPosition, exit_actions, is_eligible


class NewPoolMomentum:
    """Enter eligible pools with buy pressure and a moderate 5-minute price rise."""

    name = "new_pool_momentum"
    version = "1"

    def __init__(self, settings: MemecoinSettings):
        self._settings = settings

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        if positions:
            return list(exit_actions(positions, snapshot, self._settings))
        if not is_eligible(snapshot, self._settings):
            return []
        window = snapshot.windows["m5"]
        ratio = Decimal(window.buys) / Decimal(max(window.sells, 1))
        low = usd(self._settings.min_price_change_m5_pct)
        high = usd(self._settings.max_price_change_m5_pct)
        if ratio >= usd(self._settings.min_buy_sell_ratio) and low <= window.price_change_pct <= high:
            return [Enter(usd(self._settings.order_usd), "momentum")]
        return []


class RandomEligible:
    """Null baseline: same eligibility and exits, entry chosen by a deterministic hash draw."""

    name = "random_eligible"
    version = "1"

    def __init__(self, settings: MemecoinSettings):
        self._settings = settings

    def _draw(self, snapshot: PoolSnapshot) -> Decimal:
        key = f"{self._settings.seed}|{snapshot.network}|{snapshot.pool_address}|{snapshot.received_timestamp.isoformat()}"
        digest = hashlib.sha256(key.encode()).hexdigest()
        return Decimal(int(digest[:8], 16)) / Decimal(2**32)

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        if positions:
            return list(exit_actions(positions, snapshot, self._settings))
        if not is_eligible(snapshot, self._settings):
            return []
        if self._draw(snapshot) < usd(self._settings.random_entry_probability):
            return [Enter(usd(self._settings.order_usd), "random")]
        return []


class NoTrade:
    name = "no_trade"
    version = "1"

    def __init__(self, settings: MemecoinSettings):
        self._settings = settings

    def on_snapshot(self, snapshot: PoolSnapshot, positions: Sequence[OpenPosition]) -> list[Action]:
        return []


_FACTORIES = {
    NewPoolMomentum.name: NewPoolMomentum,
    RandomEligible.name: RandomEligible,
    NoTrade.name: NoTrade,
}
STRATEGY_NAMES = tuple(_FACTORIES)


def build_strategy(name: str, settings: MemecoinSettings) -> MemeStrategy:
    factory = _FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"unknown meme coin strategy: {name!r} (available: {', '.join(STRATEGY_NAMES)})")
    return factory(settings)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_strategies.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/strategy.py src/prediction_engine/memecoin/strategies.py tests/test_memecoin_strategies.py
git commit -m "Add meme coin strategy interface, momentum and random baselines"
```

---

### Task 6: Paper engine (latency, cash, positions, marks)

**Files:**
- Create: `src/prediction_engine/memecoin/engine.py`
- Test: `tests/test_memecoin_engine.py`

**Interfaces:**
- Consumes: `MemecoinSettings`, `MemeStrategy`, `Enter`, `Exit`, `OpenPosition`, `quote_buy`, `quote_sell`, `is_unsellable`, `SimConfig`, `MemeTrade`, `PoolSnapshot`, `TradeRepository`.
- Produces: `MemeEngine(settings, strategy, *, run_id: str, trades: TradeRepository | None = None)` with `process(snapshot) -> None`, `finish() -> None`, attributes `trades: list[MemeTrade]` (all trades in order) and `cash: Decimal`.

Rules (the tests pin each): an order is decided on snapshot S at time t and executes on the first snapshot of the same pool with `received_timestamp >= t + latency` (latency 0 executes on S itself), pricing off that snapshot. Cash and `max_open_positions` are checked at decision time (reserving `usd + network_fee`); rejected decisions are recorded as `rejected` trades. A sell on an unsellable pool is rejected (`unsellable`), the position stays held and is never retried. `finish()` rejects still-pending orders (`session_ended_before_execution`) and writes a `mark` trade for every position still held (at its pool's last snapshot; `unsellable_at_end` marks 0 with no network fee).

- [ ] **Step 1: Write the failing test**

Create `tests/test_memecoin_engine.py`:

```python
from decimal import Decimal

import pytest
from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.engine import MemeEngine
from prediction_engine.memecoin.strategy import Enter, Exit


class Scripted:
    """Enters once per pool at its first snapshot; exits when the price reaches `target`."""

    name = "scripted"
    version = "1"

    def __init__(self, usd="10", target=None):
        self.usd = Decimal(usd)
        self.target = target and Decimal(target)

    def on_snapshot(self, snapshot, positions):
        if positions:
            held = [p for p in positions if not p.exit_pending]
            if self.target is not None and snapshot.price_usd >= self.target and held:
                return [Exit(held[0].position_id, "target")]
            return []
        return [Enter(self.usd, "scripted")]


def settings(**overrides):
    fields = {
        "dex_fee_rate": 0, "network_fee_usd": 0, "latency_seconds": 5, "rug_rate": 0,
        "bankroll_usd": 100, "order_usd": 10, "max_slippage": 0.5, "max_open_positions": 3,
    }
    fields.update(overrides)
    return MemecoinSettings(**fields)


def run(engine, snapshots):
    for snapshot in snapshots:
        engine.process(snapshot)
    engine.finish()
    return engine.trades


def only(trades, side, status=None):
    found = [t for t in trades if t.side == side and (status is None or t.status == status)]
    assert len(found) == 1, found
    return found[0]


def test_buy_executes_on_the_first_snapshot_at_or_after_the_latency():
    engine = MemeEngine(settings(), Scripted(), run_id="r")
    trades = run(engine, [
        make_snapshot(at=0, price="0.01"),
        make_snapshot(at=3, price="0.50"),    # before the due time: must be ignored
        make_snapshot(at=5, price="0.02"),    # due exactly at decision + 5 s: executes here
        make_snapshot(at=9, price="0.03"),
    ])
    buy = only(trades, "buy", "filled")
    assert buy.executed_at == make_snapshot(at=5).received_timestamp
    assert buy.decided_at == make_snapshot(at=0).received_timestamp
    assert Decimal("0.0199") < buy.price_usd < Decimal("0.0201")      # priced off the 0.02 snapshot, not 0.01


def test_zero_latency_executes_on_the_deciding_snapshot():
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="r")
    engine.process(make_snapshot(at=0, price="0.01"))
    assert [t.status for t in engine.trades] == ["filled"]
    assert engine.trades[0].executed_at == engine.trades[0].decided_at


def test_round_trip_profit_matches_the_hand_calculation_with_no_costs():
    # fee 0, huge pool: buy 10 USD at 0.01, sell at 0.02 -> pnl about +10
    engine = MemeEngine(settings(latency_seconds=0), Scripted(target="0.02"), run_id="r")
    liquidity = "1000000000000"
    trades = run(engine, [make_snapshot(at=0, price="0.01", liquidity=liquidity), make_snapshot(at=10, price="0.02", liquidity=liquidity)])
    pnl = sum(t.cash_effect for t in trades)
    assert Decimal("9.99") < pnl < Decimal("10.01")
    assert only(trades, "sell", "filled").reason is None
    assert engine.cash > Decimal("109.99")


def test_costs_reduce_the_result():
    free = MemeEngine(settings(latency_seconds=0), Scripted(target="0.02"), run_id="r")
    paid = MemeEngine(settings(latency_seconds=0, dex_fee_rate=0.01, network_fee_usd=0.1), Scripted(target="0.02"), run_id="r")
    liquidity = "1000000000000"
    snaps = [make_snapshot(at=0, price="0.01", liquidity=liquidity), make_snapshot(at=10, price="0.02", liquidity=liquidity)]
    run(free, snaps)
    run(paid, snaps)
    assert paid.cash < free.cash - Decimal("0.3")


def test_thin_pool_rejects_the_buy_and_keeps_the_cash():
    engine = MemeEngine(settings(max_slippage=0.05), Scripted(), run_id="r")
    trades = run(engine, [make_snapshot(at=0, liquidity="100"), make_snapshot(at=6, liquidity="100")])
    rejected = only(trades, "buy", "rejected")
    assert rejected.reason == "slippage" and rejected.cash_effect == 0
    assert engine.cash == Decimal(100)


def test_insufficient_cash_and_position_cap_reject_at_decision_time():
    engine = MemeEngine(settings(bankroll_usd=15, order_usd=10, latency_seconds=0), Scripted(), run_id="r")
    run(engine, [make_snapshot(pool="a"), make_snapshot(pool="b")])
    assert [t.status for t in engine.trades if t.side == "buy"] == ["filled", "rejected"]
    assert [t.reason for t in engine.trades if t.status == "rejected"] == ["insufficient_cash"]

    capped = MemeEngine(settings(max_open_positions=1, latency_seconds=0), Scripted(), run_id="r")
    run(capped, [make_snapshot(pool="a"), make_snapshot(pool="b")])
    assert [t.reason for t in capped.trades if t.status == "rejected"] == ["max_open_positions"]


def test_pending_buys_reserve_cash_so_two_orders_cannot_overspend():
    engine = MemeEngine(settings(bankroll_usd=15, order_usd=10, latency_seconds=5), Scripted(), run_id="r")
    run(engine, [make_snapshot(pool="a", at=0), make_snapshot(pool="b", at=1), make_snapshot(pool="a", at=6), make_snapshot(pool="b", at=7)])
    assert sum(1 for t in engine.trades if t.status == "filled") == 1
    assert engine.cash >= 0


def test_unsellable_position_stays_held_is_not_retried_and_is_marked_zero():
    engine = MemeEngine(settings(latency_seconds=0, rug_rate=1), Scripted(target="0.02"), run_id="r")
    trades = run(engine, [
        make_snapshot(at=0, price="0.01"),
        make_snapshot(at=10, price="0.02"),
        make_snapshot(at=20, price="0.03"),
        make_snapshot(at=30, price="0.04"),
    ])
    assert [t.reason for t in trades if t.status == "rejected"] == ["unsellable"]       # exactly one attempt
    mark = only(trades, "mark", "marked")
    assert mark.reason == "unsellable_at_end" and mark.usd_amount == 0 and mark.network_fee_usd == 0
    assert engine.cash == Decimal(90)


def test_open_position_is_marked_at_its_last_snapshot_even_if_the_pool_vanished():
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="r")
    liquidity = "1000000000000"
    run(engine, [
        make_snapshot(pool="a", at=0, price="0.01", liquidity=liquidity),
        make_snapshot(pool="a", at=10, price="0.05", liquidity=liquidity),   # last time pool a is seen
        make_snapshot(pool="b", at=50, price="0.01", liquidity=liquidity),
    ])
    marks = {t.pool_address: t for t in engine.trades if t.side == "mark"}
    assert set(marks) == {"a", "b"}
    assert marks["a"].reason == "open_at_end"
    assert marks["a"].executed_at == make_snapshot(at=10).received_timestamp
    assert Decimal("49.9") < marks["a"].usd_amount < Decimal("50.1")        # 1000 tokens * 0.05


def test_orders_pending_at_the_end_are_rejected_not_executed():
    engine = MemeEngine(settings(latency_seconds=60), Scripted(), run_id="r")
    trades = run(engine, [make_snapshot(at=0), make_snapshot(at=10)])
    assert [(t.side, t.status, t.reason) for t in trades] == [("buy", "rejected", "session_ended_before_execution")]
    assert engine.cash == Decimal(100)


def test_pending_sell_at_the_end_keeps_the_position_marked():
    engine = MemeEngine(settings(latency_seconds=100), Scripted(target="0.02"), run_id="r")
    liquidity = "1000000000000"
    trades = run(engine, [
        make_snapshot(at=0, price="0.01", liquidity=liquidity), make_snapshot(at=100, price="0.01", liquidity=liquidity),
        make_snapshot(at=110, price="0.02", liquidity=liquidity),
    ])
    assert [t.reason for t in trades if t.status == "rejected"] == ["session_ended_before_execution"]
    assert only(trades, "mark", "marked").reason == "open_at_end"


def test_identical_snapshot_timestamps_are_processed_in_the_given_order():
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="r")
    run(engine, [make_snapshot(pool="a", at=0), make_snapshot(pool="b", at=0), make_snapshot(pool="c", at=0)])
    assert [t.pool_address for t in engine.trades if t.side == "buy"] == ["a", "b", "c"]


def test_runs_are_deterministic():
    snaps = [make_snapshot(pool=f"p{i % 3}", at=i * 7, price=str(0.01 + i * 0.001)) for i in range(30)]

    def go():
        engine = MemeEngine(settings(rug_rate=0.3, seed=2), Scripted(target="0.02"), run_id="r")
        return run(engine, snaps)

    assert go() == go()


def test_trades_are_persisted_when_a_repository_is_given(tmp_path):
    from prediction_engine.memecoin.storage import TradeRepository
    from prediction_engine.storage import Database

    database = Database.open(tmp_path / "m.db")
    repo = TradeRepository(database)
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="r", trades=repo)
    run(engine, [make_snapshot(at=0)])
    assert repo.list("r") == engine.trades and len(engine.trades) == 2   # filled buy + end mark
    database.close()


def test_trade_ids_are_unique_and_stable():
    engine = MemeEngine(settings(latency_seconds=0), Scripted(), run_id="run-x")
    run(engine, [make_snapshot(pool="a"), make_snapshot(pool="b")])
    ids = [t.trade_id for t in engine.trades]
    assert len(set(ids)) == len(ids) and all(i.startswith("run-x-t") for i in ids)


@pytest.mark.parametrize("latency", [0, 5])
def test_no_crash_on_zero_liquidity_snapshots(latency):
    engine = MemeEngine(settings(latency_seconds=latency), Scripted(target="0.02"), run_id="r")
    run(engine, [make_snapshot(at=0, liquidity="0"), make_snapshot(at=6, liquidity="0")])
    assert all(t.status != "filled" for t in engine.trades if t.side == "buy")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_engine.py -q`
Expected: FAIL with `ModuleNotFoundError ... engine`

- [ ] **Step 3: Write minimal implementation**

Create `src/prediction_engine/memecoin/engine.py`:

```python
"""Paper execution engine for meme coin snapshots.

Orders decided on a snapshot at time t execute on the first snapshot of the SAME pool received at or
after t + latency (latency 0 executes on the deciding snapshot), priced off that later snapshot.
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
        self._pending: list[_Pending] = []
        self._last: dict[PoolKey, PoolSnapshot] = {}
        self._trade_counter = 0
        self._position_counter = 0

    # ------------------------------------------------------------------ public

    def process(self, snapshot: PoolSnapshot) -> None:
        key = (snapshot.network, snapshot.pool_address)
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
        if any(order.key == key and order.kind == "buy" for order in self._pending):
            return
        self._position_counter += 1
        position_id = f"p{self._position_counter}"
        order = _Pending("buy", key, position_id, action.usd, snapshot.received_timestamp,
                         snapshot.received_timestamp + self._latency, action.reason)
        slots = len(self._positions) + sum(1 for pending in self._pending if pending.kind == "buy")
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_engine.py -q`
Expected: PASS. If `test_pending_buys_reserve_cash...` or the hand-calculated tests differ by rounding, fix the implementation, not the expectation (the expectations are derived by hand in the comments).

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/engine.py tests/test_memecoin_engine.py
git commit -m "Add meme coin paper engine with latency, cash and rug handling"
```

---

### Task 7: Replay runner

**Files:**
- Create: `src/prediction_engine/memecoin/replay.py`
- Test: `tests/test_memecoin_replay.py`

**Interfaces:**
- Consumes: `Database`, `SnapshotRepository`, `TradeRepository`, `LedgerRepository`, `StrategyRun`, `parse_pool`, `MemeEngine`, `build_strategy`.
- Produces:
  - `load_snapshots(source: Database, start: datetime, end: datetime) -> Iterator[PoolSnapshot]` (skips rows that do not parse)
  - `ReplayResult(run_id: str, snapshots: int, skipped: int, warnings: list[str])` (frozen dataclass)
  - `run_replay(settings, strategy_name, source: Database, start, end, *, target_path: Path, run_id: str) -> ReplayResult` (writes a new database; raises `FileExistsError` if it exists; records a `runs` row with `strategy = "meme:<name>"`, `status "completed"`, `stop_reason "replay_complete"`)
  - `run_in_memory(settings, strategy_name, source, start, end, *, run_id: str = "memory") -> list[MemeTrade]`

- [ ] **Step 1: Write the failing test**

Create `tests/test_memecoin_replay.py`:

```python
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, raw_item

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.replay import load_snapshots, run_in_memory, run_replay
from prediction_engine.memecoin.storage import SnapshotRepository, TradeRepository
from prediction_engine.storage import Database

START = NOW - timedelta(hours=1)
END = NOW + timedelta(hours=1)


def settings(**overrides):
    fields = {"latency_seconds": 5, "rug_rate": 0, "max_slippage": 0.5}
    fields.update(overrides)
    return MemecoinSettings(**fields)


@pytest.fixture
def source(tmp_path):
    database = Database.open(tmp_path / "memecoin.db")
    repo = SnapshotRepository(database)
    # momentum scenario: eligible, buy pressure, then a doubling price
    for seconds, price in [(0, "0.01"), (10, "0.01"), (30, "0.02"), (60, "0.02"), (90, "0.02")]:
        repo.append("solana", "pool-1", "geckoterminal", NOW + timedelta(seconds=seconds), raw_item("pool-1", price=price))
    yield database
    database.close()


def test_load_snapshots_skips_malformed_rows_and_keeps_order(source):
    bad = raw_item("pool-2")
    bad["attributes"]["base_token_price_usd"] = "0"
    SnapshotRepository(source).append("solana", "pool-2", "geckoterminal", NOW + timedelta(seconds=15), bad)
    snapshots = list(load_snapshots(source, START, END))
    assert [s.pool_address for s in snapshots] == ["pool-1"] * 5
    assert [s.received_timestamp for s in snapshots] == sorted(s.received_timestamp for s in snapshots)


def test_replay_runs_the_strategy_and_writes_a_separate_database(tmp_path, source):
    result = run_replay(settings(), "new_pool_momentum", source, START, END, target_path=tmp_path / "r.db", run_id="meme-r1")

    assert result.run_id == "meme-r1" and result.snapshots == 5 and result.skipped == 0 and result.warnings == []
    target = Database.open_readonly(tmp_path / "r.db")
    run = target.connection.execute("SELECT * FROM runs WHERE run_id = 'meme-r1'").fetchone()
    assert run["status"] == "completed" and run["stop_reason"] == "replay_complete"
    assert run["strategy"] == "meme:new_pool_momentum"
    trades = TradeRepository(target).list("meme-r1")
    target.connection.close()
    filled = [t for t in trades if t.status == "filled"]
    assert [t.side for t in filled] == ["buy", "sell"]
    pnl = sum(t.cash_effect for t in filled)
    # buy 10.00 + 0.05 network fee; sell about 19.74 - 0.05 (hand calculation in the plan: about +9.64)
    assert Decimal("9.5") < pnl < Decimal("9.8")


def test_replay_never_mutates_the_source(tmp_path, source):
    before = source.connection.execute("SELECT COUNT(*) FROM meme_snapshots").fetchone()[0]
    run_replay(settings(), "new_pool_momentum", source, START, END, target_path=tmp_path / "r.db", run_id="x")
    assert source.connection.execute("SELECT COUNT(*) FROM meme_snapshots").fetchone()[0] == before
    assert source.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_replay_refuses_to_overwrite_an_existing_database(tmp_path, source):
    run_replay(settings(), "no_trade", source, START, END, target_path=tmp_path / "r.db", run_id="x")
    with pytest.raises(FileExistsError):
        run_replay(settings(), "no_trade", source, START, END, target_path=tmp_path / "r.db", run_id="y")


def test_identical_input_and_settings_replay_identically(tmp_path, source):
    first = run_in_memory(settings(), "new_pool_momentum", source, START, END)
    second = run_in_memory(settings(), "new_pool_momentum", source, START, END)
    assert first == second and first


def test_changed_latency_costs_or_changes_the_result(tmp_path, source):
    fast = run_in_memory(settings(latency_seconds=0), "new_pool_momentum", source, START, END)
    slow = run_in_memory(settings(latency_seconds=45), "new_pool_momentum", source, START, END)
    assert [t.executed_at for t in fast] != [t.executed_at for t in slow]


def test_unknown_strategy_fails_before_creating_files(tmp_path, source):
    with pytest.raises(ValueError, match="unknown meme coin strategy"):
        run_replay(settings(), "moon", source, START, END, target_path=tmp_path / "r.db", run_id="x")
    assert not (tmp_path / "r.db").exists()


def test_empty_range_completes_with_a_warning(tmp_path, source):
    result = run_replay(settings(), "new_pool_momentum", source, NOW + timedelta(days=5), NOW + timedelta(days=6),
                        target_path=tmp_path / "r.db", run_id="empty")
    assert result.snapshots == 0 and result.warnings and "no snapshots" in result.warnings[0]


def test_malformed_rows_are_counted_as_skipped(tmp_path, source):
    bad = raw_item("pool-2")
    bad["attributes"].pop("address")
    SnapshotRepository(source).append("solana", "pool-2", "geckoterminal", NOW + timedelta(seconds=15), bad)
    result = run_replay(settings(), "no_trade", source, START, END, target_path=tmp_path / "r.db", run_id="x")
    assert result.snapshots == 5 and result.skipped == 1


def test_failed_replay_marks_the_run_failed_and_releases_the_file(tmp_path, source, monkeypatch):
    from prediction_engine.memecoin import replay as replay_module

    def boom(self, snapshot):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(replay_module.MemeEngine, "process", boom)
    with pytest.raises(RuntimeError):
        run_replay(settings(), "new_pool_momentum", source, START, END, target_path=tmp_path / "r.db", run_id="bad")
    target = Database.open_readonly(tmp_path / "r.db")
    run = target.connection.execute("SELECT status, stop_reason FROM runs WHERE run_id = 'bad'").fetchone()
    target.connection.close()
    assert (run["status"], run["stop_reason"]) == ("failed", "RuntimeError")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_replay.py -q`
Expected: FAIL with `ModuleNotFoundError ... replay`

- [ ] **Step 3: Write minimal implementation**

Create `src/prediction_engine/memecoin/replay.py`:

```python
"""Deterministic replay of stored pool snapshots through the paper engine.

Snapshots are processed in receipt order (insertion id breaks ties). The source recording is only
read; a replay writes a NEW database and refuses to overwrite one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from prediction_engine.config import MemecoinSettings
from prediction_engine.domain import StrategyRun
from prediction_engine.storage import Database, LedgerRepository

from .engine import MemeEngine
from .models import MemeTrade, PoolSnapshot, usd
from .normalize import parse_pool
from .storage import SnapshotRepository, TradeRepository
from .strategies import build_strategy


@dataclass(frozen=True)
class ReplayResult:
    run_id: str
    snapshots: int
    skipped: int
    warnings: list[str] = field(default_factory=list)


def settings_fingerprint(settings: MemecoinSettings) -> str:
    return hashlib.sha256(settings.model_dump_json().encode()).hexdigest()[:16]


def _iterate(source: Database, start: datetime, end: datetime, counters: dict[str, int]) -> Iterator[PoolSnapshot]:
    for stored in SnapshotRepository(source).iter_range(start, end):
        snapshot = parse_pool(stored.raw, stored.network, stored.received, stored.source)
        if snapshot is None:
            counters["skipped"] += 1
            continue
        counters["snapshots"] += 1
        yield snapshot


def load_snapshots(source: Database, start: datetime, end: datetime) -> Iterator[PoolSnapshot]:
    return _iterate(source, start, end, {"snapshots": 0, "skipped": 0})


def run_in_memory(
    settings: MemecoinSettings, strategy_name: str, source: Database, start: datetime, end: datetime,
    *, run_id: str = "memory",
) -> list[MemeTrade]:
    """Replay without persisting anything; used by comparisons and sensitivity runs."""
    engine = MemeEngine(settings, build_strategy(strategy_name, settings), run_id=run_id)
    for snapshot in load_snapshots(source, start, end):
        engine.process(snapshot)
    engine.finish()
    return engine.trades


def run_replay(
    settings: MemecoinSettings, strategy_name: str, source: Database, start: datetime, end: datetime,
    *, target_path: Path, run_id: str,
) -> ReplayResult:
    strategy = build_strategy(strategy_name, settings)          # fail before touching the filesystem
    target_path = Path(target_path)
    if target_path.exists():
        raise FileExistsError(f"replay database already exists: {target_path}")
    target = Database.open(target_path)
    ledger = LedgerRepository(target)
    ledger.record_run(StrategyRun(
        run_id=run_id, strategy=f"meme:{strategy.name}", strategy_version=strategy.version, started_at=start,
        bankroll=usd(settings.bankroll_usd), status="running",
        metrics={
            "mode": "memecoin-replay", "settings_fingerprint": settings_fingerprint(settings),
            "range_start": start.isoformat(), "range_end": end.isoformat(), "rug_rate": settings.rug_rate,
            "seed": settings.seed, "latency_seconds": settings.latency_seconds,
        },
    ))
    engine = MemeEngine(settings, strategy, run_id=run_id, trades=TradeRepository(target))
    counters = {"snapshots": 0, "skipped": 0}
    last = start
    try:
        for snapshot in _iterate(source, start, end, counters):
            engine.process(snapshot)
            last = snapshot.received_timestamp
        engine.finish()
    except BaseException as exc:
        ledger.close_run(run_id, ended_at=last, status="failed", stop_reason=type(exc).__name__)
        target.close()
        raise
    ledger.close_run(run_id, ended_at=last, status="completed", stop_reason="replay_complete")
    target.checkpoint()
    target.close()
    warnings = [] if counters["snapshots"] else ["no snapshots fall in the range: nothing was simulated"]
    return ReplayResult(run_id, counters["snapshots"], counters["skipped"], warnings)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_replay.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
ruff check src tests --output-format concise | tail -3
git add src/prediction_engine/memecoin/replay.py tests/test_memecoin_replay.py
git commit -m "Add meme coin replay runner"
```

---

### Task 8: Report and rug sensitivity

**Files:**
- Create: `src/prediction_engine/memecoin/reports.py`
- Test: `tests/test_memecoin_reports.py`

**Interfaces:**
- Consumes: `MemeTrade`, `TradeRepository`, `MemecoinSettings`, `Database`, `run_in_memory`.
- Produces:
  - `summarize_trades(trades: Sequence[MemeTrade], settings) -> dict` with keys `positions` (`opened`, `closed`, `open_marked`, `stuck`), `pnl` (`total`, `mean`, `median`, `p10`, `best`, `worst`, `win_rate`, `worst_five`), `costs` (`dex_fees`, `network_fees`), `rejections` (reason -> count), `rug_like` (count of stuck positions or losses of at least 90% of cost), `caveats`, `assumptions`
  - `build_meme_report(database: Database, run_id: str, settings) -> dict` (adds `run_id`, `strategy`, `status`, `started_at`, `ended_at`; raises `KeyError` for an unknown run)
  - `rug_sensitivity(settings, strategy_name, source, start, end, rates: Sequence[float]) -> list[dict]` (one row per requested rate in request order: `rug_rate`, `positions`, `total_pnl`, `worst`)
  - `MIN_POSITIONS = 30`, `MIN_DAYS = 3`

Position PnL = sum of `cash_effect` of its `filled`/`marked` trades. A position exists when it has a filled buy. Class: has a filled sell -> `closed`; else `unsellable_at_end` mark -> `stuck`; else `open_marked`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_memecoin_reports.py`:

```python
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, raw_item
from test_memecoin_models import trade

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.reports import MIN_POSITIONS, build_meme_report, rug_sensitivity, summarize_trades
from prediction_engine.memecoin.replay import run_replay
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database

S = MemecoinSettings()


def position_trades(pid, buy_usd, sell_usd=None, *, mark=None, stuck=False, fee="0", nfee="0"):
    out = [trade(trade_id=f"{pid}-b", position_id=pid, side="buy", usd_amount=Decimal(buy_usd),
                 fee_usd=Decimal(fee), network_fee_usd=Decimal(nfee))]
    if sell_usd is not None:
        out.append(trade(trade_id=f"{pid}-s", position_id=pid, side="sell", usd_amount=Decimal(sell_usd),
                         fee_usd=Decimal(fee), network_fee_usd=Decimal(nfee)))
    if mark is not None or stuck:
        out.append(trade(trade_id=f"{pid}-m", position_id=pid, side="mark", status="marked",
                         usd_amount=Decimal(mark or 0), network_fee_usd=Decimal(0 if stuck else nfee),
                         reason="unsellable_at_end" if stuck else "open_at_end"))
    return out


def test_summary_matches_a_hand_calculation():
    trades = (
        position_trades("a", "10", "15")                    # +5
        + position_trades("b", "10", "4")                   # -6
        + position_trades("c", "10", mark="7")              # -3 marked
        + position_trades("d", "10", stuck=True)            # -10 stuck, rug-like
    )
    summary = summarize_trades(trades, S)
    assert summary["positions"] == {"opened": 4, "closed": 2, "open_marked": 1, "stuck": 1}
    assert summary["pnl"]["total"] == "-14"
    assert summary["pnl"]["mean"] == "-3.5"
    assert summary["pnl"]["best"] == "5" and summary["pnl"]["worst"] == "-10"
    assert summary["pnl"]["win_rate"] == "0.25"
    assert summary["pnl"]["worst_five"] == ["-10", "-6", "-3", "5"]
    assert summary["rug_like"] == 1


def test_costs_and_rejections_are_reported_and_rejected_trades_cost_nothing():
    trades = position_trades("a", "10", "12", fee="0.05", nfee="0.05")
    trades.append(trade(trade_id="r1", position_id="z", status="rejected", reason="slippage", quantity=Decimal(0)))
    trades.append(trade(trade_id="r2", position_id="y", status="rejected", reason="slippage", quantity=Decimal(0)))
    trades.append(trade(trade_id="r3", position_id="x", status="rejected", reason="insufficient_cash", quantity=Decimal(0)))
    summary = summarize_trades(trades, S)
    assert summary["costs"] == {"dex_fees": "0.10", "network_fees": "0.10"}
    assert summary["rejections"] == {"insufficient_cash": 1, "slippage": 2}
    assert summary["positions"]["opened"] == 1


def test_empty_summary_is_safe_and_caveated():
    summary = summarize_trades([], S)
    assert summary["positions"]["opened"] == 0
    assert summary["pnl"]["total"] == "0" and summary["pnl"]["mean"] is None and summary["pnl"]["win_rate"] is None
    assert any("positions" in caveat for caveat in summary["caveats"])


def test_caveats_flag_small_samples_days_and_never_report_sharpe():
    trades = position_trades("a", "10", "12")
    summary = summarize_trades(trades, S)
    joined = " ".join(summary["caveats"])
    assert f"{MIN_POSITIONS}" in joined and "UTC day" in joined and "sharpe" in joined.lower()
    assert "sharpe" not in {key.lower() for key in summary}
    many = []
    for i in range(MIN_POSITIONS):
        many += position_trades(f"p{i}", "10", "11")
    assert not any("only" in c and "positions" in c for c in summarize_trades(many, S)["caveats"])


def test_assumptions_always_state_the_rug_rate_and_the_pool_model():
    summary = summarize_trades([], MemecoinSettings(rug_rate=0.25, seed=9, latency_seconds=7))
    text = " ".join(summary["assumptions"])
    assert "0.25" in text and "unsellable" in text and "7" in text and "liquidity" in text and "seed 9" in text


@pytest.fixture
def source(tmp_path):
    database = Database.open(tmp_path / "memecoin.db")
    repo = SnapshotRepository(database)
    for pool in ("p1", "p2", "p3"):
        for seconds, price in [(0, "0.01"), (10, "0.01"), (30, "0.02"), (60, "0.02"), (90, "0.02")]:
            repo.append("solana", pool, "geckoterminal", NOW + timedelta(seconds=seconds), raw_item(pool, price=price))
    yield database
    database.close()


def test_build_report_from_a_replayed_run(tmp_path, source):
    settings = MemecoinSettings(rug_rate=0, max_slippage=0.5, max_open_positions=5)
    run_replay(settings, "new_pool_momentum", source, NOW - timedelta(hours=1), NOW + timedelta(hours=1),
               target_path=tmp_path / "r.db", run_id="meme-1")
    target = Database.open_readonly(tmp_path / "r.db")
    report = build_meme_report(target, "meme-1", settings)
    target.connection.close()
    assert report["run_id"] == "meme-1" and report["status"] == "completed"
    assert report["strategy"] == "meme:new_pool_momentum"
    assert report["positions"]["opened"] == 3 and report["positions"]["closed"] == 3
    assert Decimal(report["pnl"]["total"]) > 20


def test_unknown_run_raises(tmp_path):
    database = Database.open(tmp_path / "x.db")
    with pytest.raises(KeyError):
        build_meme_report(database, "missing", S)
    database.close()


def test_rug_sensitivity_lists_every_rate_in_request_order(source):
    settings = MemecoinSettings(max_slippage=0.5, max_open_positions=5)
    rows = rug_sensitivity(settings, "new_pool_momentum", source, NOW - timedelta(hours=1), NOW + timedelta(hours=1), [1.0, 0.0, 0.5])
    assert [row["rug_rate"] for row in rows] == [1.0, 0.0, 0.5]
    by_rate = {row["rug_rate"]: Decimal(row["total_pnl"]) for row in rows}
    assert by_rate[1.0] < by_rate[0.0], "every exit unsellable must cost more than none"
    assert all(set(row) == {"rug_rate", "positions", "total_pnl", "worst"} for row in rows)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_reports.py -q`
Expected: FAIL with `ModuleNotFoundError ... reports`

- [ ] **Step 3: Write minimal implementation**

Create `src/prediction_engine/memecoin/reports.py`:

```python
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
        f"rug/honeypot: {settings.rug_rate} of entries are assumed unsellable (hash of seed {settings.seed} and pool id); "
        "this is an assumption, not a measurement: see the sensitivity table",
        "pool model: constant product with the quote reserve taken as half the snapshot liquidity in USD; "
        "each order is quoted against its own snapshot",
        f"latency {settings.latency_seconds} s: orders execute on the first later snapshot of the pool; "
        "price moves between snapshots are not simulated",
        f"costs: DEX fee {settings.dex_fee_rate}, network fee {settings.network_fee_usd} USD per transaction, "
        f"entry slippage tolerance {settings.max_slippage}; exits are never rejected for slippage",
        "exit rules use the snapshot spot price; sizes are USD, with no EUR conversion",
        "open positions are marked at their last snapshot as if sold with price impact",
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
            "rug_rate": rate, "positions": summary["positions"]["opened"],
            "total_pnl": summary["pnl"]["total"], "worst": summary["pnl"]["worst"],
        })
    return rows
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_reports.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/prediction_engine/memecoin/reports.py tests/test_memecoin_reports.py
git commit -m "Add meme coin report with loss tail, caveats and rug sensitivity"
```

---

### Task 9: HTTP client, collector and CLI

**Files:**
- Create: `src/prediction_engine/memecoin/http.py`, `collector.py`, `cli.py`
- Modify: `src/prediction_engine/cli.py`
- Test: `tests/test_memecoin_collector.py`, `tests/test_memecoin_cli.py`

**Interfaces:**
- Consumes: `MemecoinSettings`, `SnapshotRepository`, `parse_pool`, `run_replay`, `run_in_memory`, `build_meme_report`, `summarize_trades`, `rug_sensitivity`, `build_strategy`, `STRATEGY_NAMES`, `Database`.
- Produces:
  - `RateLimitedError(retry_after: float)`; `JsonHttp` Protocol: `async get_json(url: str) -> dict`
  - `HttpxJsonClient(*, min_interval_seconds: float, client: httpx.AsyncClient | None = None, timeout: float = 15.0, monotonic=time.monotonic, sleep=asyncio.sleep)` with `get_json`, `aclose`
  - `Collector(settings, http, snapshots, *, clock=utcnow, wait=<real>, logger=None)` with `async cycle()` (at most one HTTP request), `async run(stop_event)`, `stats: Counter`
  - `GT_BASE = "https://api.geckoterminal.com/api/v2"`
  - CLI: `add_memecoin_parser(commands)`, `run_memecoin(parser, args)`; commands `memecoin collect|replay|report|compare`; `MEME_DATABASE_NAME = "memecoin.db"`

Collector behavior: round-robin over networks; each cycle makes ONE call: discovery (`/networks/{n}/new_pools?page=1`) when that network's last discovery is older than `new_pools_poll_seconds`, otherwise one sampling batch (`/networks/{n}/pools/multi/{a,b,...}`, oldest-sampled first, up to `batch_size`). Raw items are stored BEFORE parsing; unparsable items are counted and not tracked. Tracking: only pools with `liquidity >= track_min_liquidity_usd`, at most `max_tracked_pools`, dropped after `track_max_age_seconds`; sampling interval is `dense_sample_seconds` while younger than `dense_window_seconds`, else `sparse_sample_seconds`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_memecoin_collector.py`:

```python
import asyncio
import json
from datetime import timedelta

import pytest
from memecoin_helpers import NOW, raw_item

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.collector import GT_BASE, Collector
from prediction_engine.memecoin.http import RateLimitedError
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database


class FakeHttp:
    def __init__(self, responses):
        self.responses = responses            # url -> payload | Exception | list of those (consumed in order)
        self.calls: list[str] = []

    async def get_json(self, url):
        self.calls.append(url)
        value = self.responses[url]
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        if isinstance(value, Exception):
            raise value
        return value


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def new_pools_url(network):
    return f"{GT_BASE}/networks/{network}/new_pools?page=1"


def multi_url(network, *addresses):
    return f"{GT_BASE}/networks/{network}/pools/multi/{','.join(addresses)}"


def build(tmp_path, responses, **overrides):
    fields = {"networks": ["solana"], "new_pools_poll_seconds": 60, "dense_sample_seconds": 60, "batch_size": 30}
    fields.update(overrides)
    settings = MemecoinSettings(**fields)
    database = Database.open(tmp_path / "m.db")
    repo = SnapshotRepository(database)
    http = FakeHttp(responses)
    clock = Clock()
    collector = Collector(settings, http, repo, clock=clock)
    return collector, http, repo, clock, database


def stored(repo, network="solana"):
    return list(repo.iter_range(NOW - timedelta(days=1), NOW + timedelta(days=1)))


@pytest.mark.asyncio
async def test_discovery_stores_raw_items_and_tracks_liquid_pools(tmp_path):
    payload = {"data": [raw_item("a", liquidity="9000"), raw_item("b", liquidity="10")]}   # b is below the tracking floor
    collector, http, repo, clock, db = build(tmp_path, {new_pools_url("solana"): payload})

    await collector.cycle()

    assert http.calls == [new_pools_url("solana")]
    assert [s.pool_address for s in stored(repo)] == ["a", "b"], "every item is stored raw, tracked or not"
    assert stored(repo)[0].raw == payload["data"][0]
    assert collector.stats["snapshots"] == 2
    assert list(collector._tracked) == [("solana", "a")]
    db.close()


@pytest.mark.asyncio
async def test_each_cycle_makes_at_most_one_request_and_samples_when_due(tmp_path):
    responses = {
        new_pools_url("solana"): {"data": [raw_item("a", liquidity="9000"), raw_item("b", liquidity="9000")]},
        multi_url("solana", "a", "b"): {"data": [raw_item("a", price="0.02", liquidity="9000"), raw_item("b", price="0.03", liquidity="9000")]},
    }
    collector, http, repo, clock, db = build(tmp_path, responses)
    await collector.cycle()                                  # discovery
    await collector.cycle()                                  # nothing is due yet: no request at all
    assert http.calls == [new_pools_url("solana")]

    responses[new_pools_url("solana")] = {"data": []}        # the next discovery lists no pools
    clock.advance(61)
    await collector.cycle()                                  # discovery is due again before sampling
    assert http.calls[-1] == new_pools_url("solana") and len(http.calls) == 2
    await collector.cycle()                                  # now the tracked pools are due
    assert http.calls[-1] == multi_url("solana", "a", "b") and len(http.calls) == 3

    prices = sorted(s.raw["attributes"]["base_token_price_usd"] for s in stored(repo))
    assert prices == ["0.01", "0.01", "0.02", "0.03"]
    db.close()


@pytest.mark.asyncio
async def test_sampling_batches_oldest_first_and_respects_the_batch_size(tmp_path):
    items = [raw_item(f"p{i}", liquidity="9000") for i in range(5)]
    responses = {new_pools_url("solana"): {"data": items}}
    collector, http, repo, clock, db = build(tmp_path, responses, batch_size=2, new_pools_poll_seconds=3600)
    await collector.cycle()
    clock.advance(61)
    responses[multi_url("solana", "p0", "p1")] = {"data": [raw_item("p0", liquidity="9000"), raw_item("p1", liquidity="9000")]}
    await collector.cycle()
    assert http.calls[-1] == multi_url("solana", "p0", "p1")
    db.close()


@pytest.mark.asyncio
async def test_networks_are_visited_round_robin(tmp_path):
    responses = {new_pools_url("solana"): {"data": []}, new_pools_url("base"): {"data": []}}
    collector, http, repo, clock, db = build(tmp_path, responses, networks=["solana", "base"])
    await collector.cycle()
    await collector.cycle()
    assert http.calls == [new_pools_url("solana"), new_pools_url("base")]
    db.close()


@pytest.mark.asyncio
async def test_malformed_items_are_stored_raw_counted_and_not_tracked(tmp_path):
    bad = raw_item("bad")
    bad["attributes"]["base_token_price_usd"] = "0"
    payload = {"data": [bad, "garbage", {"no": "attributes"}, raw_item("ok", liquidity="9000")]}
    collector, http, repo, clock, db = build(tmp_path, {new_pools_url("solana"): payload})
    await collector.cycle()
    assert [s.pool_address for s in stored(repo)] == ["bad", "ok"]
    assert collector.stats["malformed_item"] >= 3
    assert list(collector._tracked) == [("solana", "ok")]
    db.close()


@pytest.mark.asyncio
async def test_non_list_payload_is_counted_not_fatal(tmp_path):
    collector, http, repo, clock, db = build(tmp_path, {new_pools_url("solana"): {"data": "nope"}})
    await collector.cycle()
    assert collector.stats["malformed_payload"] == 1 and stored(repo) == []
    db.close()


@pytest.mark.asyncio
async def test_tracking_is_capped_and_old_pools_expire(tmp_path):
    items = [raw_item(f"p{i}", liquidity="9000") for i in range(4)]
    collector, http, repo, clock, db = build(
        tmp_path, {new_pools_url("solana"): {"data": items}}, max_tracked_pools=2, track_max_age_seconds=3600,
        new_pools_poll_seconds=3600,
    )
    await collector.cycle()
    assert len(collector._tracked) == 2
    clock.advance(10_000)                              # the pools are now older than track_max_age_seconds
    collector._due_batch("solana", clock())
    assert collector._tracked == {}
    db.close()


@pytest.mark.asyncio
async def test_missing_pools_in_a_batch_do_not_cause_hammering(tmp_path):
    responses = {
        new_pools_url("solana"): {"data": [raw_item("a", liquidity="9000")]},
        multi_url("solana", "a"): {"data": []},
    }
    collector, http, repo, clock, db = build(tmp_path, responses, new_pools_poll_seconds=3600)
    await collector.cycle()
    clock.advance(61)
    await collector.cycle()
    assert collector.stats["pool_missing"] == 1
    before = len(http.calls)
    await collector.cycle()                           # not due again until the interval passes
    assert len(http.calls) == before
    db.close()


@pytest.mark.asyncio
async def test_run_survives_rate_limits_and_errors_and_stops_on_request(tmp_path):
    responses = {new_pools_url("solana"): [RateLimitedError(30), ConnectionError("down"), ValueError("bad json"),
                                           {"data": [raw_item("a", liquidity="9000")]}]}
    collector, http, repo, clock, db = build(tmp_path, responses)
    stop = asyncio.Event()
    waits: list[float] = []

    async def fake_wait(event, seconds):
        waits.append(seconds)
        clock.advance(61)                             # discovery is due again on the next cycle
        if len(waits) >= 4:
            event.set()

    collector._wait = fake_wait
    await collector.run(stop)

    assert collector.stats["rate_limited"] == 1 and collector.stats["errors"] == 2
    assert waits[0] == 30, "a 429 waits at least its retry-after"
    assert waits[1] <= waits[2], "errors back off"
    assert [s.pool_address for s in stored(repo)] == ["a"]
    db.close()


@pytest.mark.asyncio
async def test_run_returns_immediately_when_already_stopped(tmp_path):
    collector, http, repo, clock, db = build(tmp_path, {})
    stop = asyncio.Event()
    stop.set()
    await collector.run(stop)
    assert http.calls == []
    db.close()
```

Create `tests/test_memecoin_cli.py`:

```python
import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from memecoin_helpers import NOW, raw_item

from prediction_engine.cli import main
from prediction_engine.memecoin.http import HttpxJsonClient, RateLimitedError
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database

RANGE = ["--from", "2026-10-09T00:00:00Z", "--to", "2026-10-10T00:00:00Z"]


def seed(data_dir):
    database = Database.open(data_dir / "memecoin.db")
    repo = SnapshotRepository(database)
    for pool in ("p1", "p2"):
        for seconds, price in [(0, "0.01"), (10, "0.01"), (30, "0.02"), (60, "0.02"), (90, "0.02")]:
            repo.append("solana", pool, "geckoterminal", NOW + timedelta(seconds=seconds), raw_item(pool, price=price))
    database.close()


def toml(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("[memecoin]\nrug_rate = 0\nmax_slippage = 0.5\nmax_open_positions = 5\n")
    return str(path)


def test_replay_writes_a_run_and_prints_the_report(tmp_path, capsys):
    seed(tmp_path)
    main(["memecoin", "replay", "--strategy", "new_pool_momentum", *RANGE, "--data-dir", str(tmp_path),
          "--config", toml(tmp_path), "--run-id", "meme-cli"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == "meme-cli" and payload["status"] == "completed"
    assert payload["positions"]["opened"] == 2 and payload["database"].endswith("meme-cli.db")
    assert (tmp_path / "meme-cli.db").exists()
    with pytest.raises(SystemExit) as error:
        main(["memecoin", "replay", "--strategy", "new_pool_momentum", *RANGE, "--data-dir", str(tmp_path),
              "--config", toml(tmp_path), "--run-id", "meme-cli"])
    assert error.value.code == 2 and "already exists" in capsys.readouterr().err


def test_replay_requires_a_recording_and_valid_times(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main(["memecoin", "replay", *RANGE, "--data-dir", str(tmp_path)])
    assert error.value.code == 2 and "no paper database" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["memecoin", "replay", "--from", "2026-10-09", "--to", "2026-10-10", "--data-dir", str(tmp_path)])
    assert "must include a timezone" in capsys.readouterr().err


def test_report_finds_a_replay_run_and_adds_rug_sensitivity(tmp_path, capsys):
    seed(tmp_path)
    main(["memecoin", "replay", "--strategy", "new_pool_momentum", *RANGE, "--data-dir", str(tmp_path),
          "--config", toml(tmp_path), "--run-id", "meme-cli"])
    capsys.readouterr()
    main(["memecoin", "report", "--run-id", "meme-cli", "--data-dir", str(tmp_path), "--config", toml(tmp_path),
          "--rug-rates", "0,0.5,1", *RANGE])
    payload = json.loads(capsys.readouterr().out)
    assert [row["rug_rate"] for row in payload["rug_sensitivity"]] == [0.0, 0.5, 1.0]
    main(["memecoin", "report", "--run-id", "nope", "--data-dir", str(tmp_path)])
    assert "unknown run" in json.loads(capsys.readouterr().out)["error"]


def test_report_rug_rates_need_a_range(tmp_path, capsys):
    seed(tmp_path)
    main(["memecoin", "replay", "--strategy", "no_trade", *RANGE, "--data-dir", str(tmp_path), "--run-id", "r"])
    capsys.readouterr()
    with pytest.raises(SystemExit):
        main(["memecoin", "report", "--run-id", "r", "--data-dir", str(tmp_path), "--rug-rates", "0,1"])
    assert "requires --from and --to" in capsys.readouterr().err


def test_compare_lists_strategies_in_request_order_without_a_best(tmp_path, capsys):
    seed(tmp_path)
    main(["memecoin", "compare", "--strategies", "random_eligible,new_pool_momentum,no_trade", *RANGE,
          "--data-dir", str(tmp_path), "--config", toml(tmp_path)])
    payload = json.loads(capsys.readouterr().out)
    assert [row["strategy"] for row in payload["strategies"]] == ["random_eligible", "new_pool_momentum", "no_trade"]
    assert "best" not in {key for row in payload["strategies"] for key in row}
    assert "no strategy is selected as best" in payload["note"]
    assert len(list(tmp_path.glob("*.db"))) == 1, "compare writes no databases besides the recording"
    with pytest.raises(SystemExit):
        main(["memecoin", "compare", "--strategies", "moon", *RANGE, "--data-dir", str(tmp_path)])


def test_collect_uses_the_memecoin_database_and_closes_the_client(tmp_path, monkeypatch):
    created = {}

    class StubClient:
        def __init__(self, **kwargs):
            created["interval"] = kwargs["min_interval_seconds"]
            created["closed"] = False

        async def aclose(self):
            created["closed"] = True

    class StubCollector:
        def __init__(self, settings, http, snapshots, **kwargs):
            created["collector"] = True

        async def run(self, stop_event):
            created["ran"] = True

    monkeypatch.setattr("prediction_engine.memecoin.cli.HttpxJsonClient", StubClient)
    monkeypatch.setattr("prediction_engine.memecoin.cli.Collector", StubCollector)

    main(["memecoin", "collect", "--data-dir", str(tmp_path), "--log-level", "ERROR"])

    assert created == {"interval": 3.0, "closed": True, "collector": True, "ran": True}
    assert (tmp_path / "memecoin.db").exists()


@pytest.mark.asyncio
async def test_http_client_spaces_requests_and_maps_429():
    sleeps = []
    clock = {"now": 100.0}

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    def handler(request):
        if request.url.path.endswith("limited"):
            return httpx.Response(429, headers={"retry-after": "12"}, json={})
        if request.url.path.endswith("list"):
            return httpx.Response(200, json=[1])
        return httpx.Response(200, json={"data": []})

    client = HttpxJsonClient(
        min_interval_seconds=3, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        monotonic=lambda: clock["now"], sleep=fake_sleep,
    )
    assert await client.get_json("https://x.test/a") == {"data": []}
    assert await client.get_json("https://x.test/b") == {"data": []}
    assert sleeps and abs(sleeps[0] - 3) < 1e-9, "the second request waits out the minimum interval"
    with pytest.raises(RateLimitedError) as limited:
        await client.get_json("https://x.test/limited")
    assert limited.value.retry_after == 12
    with pytest.raises(ValueError):
        await client.get_json("https://x.test/list")
    await client.aclose()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_memecoin_collector.py tests/test_memecoin_cli.py -q`
Expected: FAIL with `ModuleNotFoundError ... collector`

- [ ] **Step 3: Write minimal implementation**

Create `src/prediction_engine/memecoin/http.py`:

```python
"""Minimal rate-limited JSON GET client for the public GeckoTerminal API."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

import httpx


class RateLimitedError(Exception):
    def __init__(self, retry_after: float):
        super().__init__(f"rate limited; retry after {retry_after}s")
        self.retry_after = retry_after


class JsonHttp(Protocol):
    async def get_json(self, url: str) -> dict: ...


class HttpxJsonClient:
    """Spaces requests by `min_interval_seconds` and maps HTTP 429 to `RateLimitedError`."""

    def __init__(
        self, *, min_interval_seconds: float, client: httpx.AsyncClient | None = None, timeout: float = 15.0,
        monotonic: Callable[[], float] = time.monotonic, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None
        self._interval = min_interval_seconds
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_allowed = 0.0
        self._lock = asyncio.Lock()

    async def get_json(self, url: str) -> dict:
        async with self._lock:
            wait = self._next_allowed - self._monotonic()
            if wait > 0:
                await self._sleep(wait)
            try:
                response = await self._client.get(url, headers={"accept": "application/json"})
            finally:
                self._next_allowed = self._monotonic() + self._interval
        if response.status_code == 429:
            try:
                retry_after = float(response.headers.get("retry-after", "30"))
            except ValueError:
                retry_after = 30.0
            raise RateLimitedError(retry_after)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("unexpected payload: expected a JSON object")
        return payload

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
```

Create `src/prediction_engine/memecoin/collector.py`:

```python
"""Poll GeckoTerminal for new pools and keep sampling them. One request per cycle, never faster than the provider allows."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from prediction_engine.config import MemecoinSettings

from .http import JsonHttp, RateLimitedError
from .normalize import SOURCE, parse_pool
from .storage import SnapshotRepository
from .models import usd

GT_BASE = "https://api.geckoterminal.com/api/v2"
MAX_BACKOFF_SECONDS = 60.0
PoolKey = tuple[str, str]


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _real_wait(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except TimeoutError:
        pass


@dataclass
class _Tracked:
    created_at: datetime
    last_sampled: datetime


class Collector:
    def __init__(
        self, settings: MemecoinSettings, http: JsonHttp, snapshots: SnapshotRepository, *,
        clock: Callable[[], datetime] = _utcnow,
        wait: Callable[[asyncio.Event, float], Awaitable[None]] = _real_wait,
        logger: logging.Logger | None = None,
    ):
        self._settings = settings
        self._http = http
        self._snapshots = snapshots
        self._clock = clock
        self._wait = wait
        self._logger = logger or logging.getLogger("prediction_engine.memecoin")
        self._tracked: dict[PoolKey, _Tracked] = {}
        self._last_discovery: dict[str, datetime] = {}
        self._turn = 0
        self.stats: Counter[str] = Counter()

    # ------------------------------------------------------------------- cycle

    async def cycle(self) -> None:
        """Make at most one HTTP request: a discovery pass or one sampling batch."""
        networks = self._settings.networks
        order = [networks[(self._turn + offset) % len(networks)] for offset in range(len(networks))]
        now = self._clock()
        for network in order:
            last = self._last_discovery.get(network)
            if last is None or (now - last).total_seconds() >= self._settings.new_pools_poll_seconds:
                self._turn += 1
                await self._discover(network)
                return
        for network in order:
            batch = self._due_batch(network, now)
            if batch:
                self._turn += 1
                await self._sample(network, batch)
                return

    async def _discover(self, network: str) -> None:
        payload = await self._http.get_json(f"{GT_BASE}/networks/{network}/new_pools?page=1")
        received = self._clock()
        self._last_discovery[network] = received
        items = payload.get("data")
        if not isinstance(items, list):
            self.stats["malformed_payload"] += 1
            return
        for item in items:
            self._store(network, item, received, discover=True)

    async def _sample(self, network: str, addresses: list[str]) -> None:
        payload = await self._http.get_json(f"{GT_BASE}/networks/{network}/pools/multi/{','.join(addresses)}")
        received = self._clock()
        items = payload.get("data")
        if not isinstance(items, list):
            self.stats["malformed_payload"] += 1
            for address in addresses:
                self._touch(network, address, received)
            return
        returned: set[str] = set()
        for item in items:
            address = self._store(network, item, received, discover=False)
            if address:
                returned.add(address)
        for address in addresses:
            if address not in returned:
                self.stats["pool_missing"] += 1
                self._touch(network, address, received)

    def _touch(self, network: str, address: str, received: datetime) -> None:
        tracked = self._tracked.get((network, address))
        if tracked is not None:
            tracked.last_sampled = received

    def _store(self, network: str, item: object, received: datetime, *, discover: bool) -> str | None:
        attributes = item.get("attributes") if isinstance(item, dict) else None
        address = attributes.get("address") if isinstance(attributes, dict) else None
        if not isinstance(address, str) or not address:
            self.stats["malformed_item"] += 1
            return None
        self._snapshots.append(network, address, SOURCE, received, item)
        self.stats["snapshots"] += 1
        snapshot = parse_pool(item, network, received)
        if snapshot is None:
            self.stats["malformed_item"] += 1
            return address
        key = (network, address)
        if key in self._tracked:
            self._tracked[key].last_sampled = received
        elif (
            discover
            and snapshot.liquidity_usd >= usd(self._settings.track_min_liquidity_usd)
            and len(self._tracked) < self._settings.max_tracked_pools
        ):
            self._tracked[key] = _Tracked(snapshot.pool_created_at, received)
        return address

    def _due_batch(self, network: str, now: datetime) -> list[str]:
        due: list[tuple[datetime, str]] = []
        for key, tracked in list(self._tracked.items()):
            if key[0] != network:
                continue
            age = (now - tracked.created_at).total_seconds()
            if age > self._settings.track_max_age_seconds:
                del self._tracked[key]
                continue
            interval = (
                self._settings.dense_sample_seconds if age < self._settings.dense_window_seconds
                else self._settings.sparse_sample_seconds
            )
            if (now - tracked.last_sampled).total_seconds() >= interval:
                due.append((tracked.last_sampled, key[1]))
        due.sort()
        return [address for _, address in due[: self._settings.batch_size]]

    # --------------------------------------------------------------------- run

    async def run(self, stop_event: asyncio.Event) -> None:
        interval = self._settings.request_interval_seconds
        backoff = 0.0
        while not stop_event.is_set():
            try:
                await self.cycle()
                backoff = 0.0
                delay = interval
            except asyncio.CancelledError:
                raise
            except RateLimitedError as exc:
                self.stats["rate_limited"] += 1
                delay = max(exc.retry_after, interval)
                self._logger.warning("event=memecoin_rate_limited retry_after=%s", exc.retry_after)
            except Exception as exc:  # noqa: BLE001 - a provider or network failure must never stop the recorder
                self.stats["errors"] += 1
                backoff = min(max(backoff * 2, interval), MAX_BACKOFF_SECONDS)
                delay = backoff
                self._logger.warning("event=memecoin_error error=%s detail=%s backoff=%s", type(exc).__name__, exc, backoff)
            await self._wait(stop_event, delay)
```

Create `src/prediction_engine/memecoin/cli.py`:

```python
"""`prediction-engine memecoin ...` commands: collect, replay, report, compare."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
from datetime import UTC, datetime
from pathlib import Path

from prediction_engine.config import load_config
from prediction_engine.service import configure_logging
from prediction_engine.storage import Database

from .collector import Collector
from .http import HttpxJsonClient
from .replay import run_in_memory, run_replay, settings_fingerprint
from .reports import build_meme_report, rug_sensitivity, summarize_trades
from .storage import SnapshotRepository
from .strategies import STRATEGY_NAMES

MEME_DATABASE_NAME = "memecoin.db"


def add_memecoin_parser(commands) -> None:
    memecoin = commands.add_parser("memecoin", help="meme coin pool research (paper only)")
    sub = memecoin.add_subparsers(dest="memecoin_command", required=True)

    def common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--config", type=Path, default=None, help="path to a TOML configuration file")
        parser.add_argument("--data-dir", type=Path, default=None, help="directory holding memecoin.db and replay databases")

    collect = sub.add_parser("collect", help="record public pool snapshots (read only)")
    common(collect)
    collect.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))

    replay = sub.add_parser("replay", help="replay recorded snapshots through one strategy")
    common(replay)
    replay.add_argument("--strategy", default="new_pool_momentum", choices=STRATEGY_NAMES)
    replay.add_argument("--from", dest="start", required=True, help="range start (ISO-8601 with timezone)")
    replay.add_argument("--to", dest="end", required=True, help="range end (ISO-8601 with timezone)")
    replay.add_argument("--run-id", default=None)

    report = sub.add_parser("report", help="report a replay run")
    common(report)
    report.add_argument("--run-id", required=True)
    report.add_argument("--rug-rates", default=None, help="comma-separated rug rates for a sensitivity table (needs --from/--to)")
    report.add_argument("--from", dest="start", default=None)
    report.add_argument("--to", dest="end", default=None)

    compare = sub.add_parser("compare", help="replay the same range once per strategy and list the results side by side")
    common(compare)
    compare.add_argument("--strategies", required=True, help="comma-separated strategy names")
    compare.add_argument("--from", dest="start", required=True)
    compare.add_argument("--to", dest="end", required=True)


def _load(parser, args):
    try:
        settings = load_config(args.config)
    except ValueError as exc:
        parser.error(str(exc))
    data_dir = args.data_dir if args.data_dir is not None else settings.data_dir
    return settings.memecoin, data_dir


def _open_source(parser, data_dir: Path) -> Database:
    try:
        return Database.open_readonly(data_dir / MEME_DATABASE_NAME)
    except (FileNotFoundError, RuntimeError) as exc:
        parser.error(str(exc))


def run_memecoin(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    from prediction_engine.cli import _parse_instant        # lazy: cli imports this module

    command = args.memecoin_command
    settings, data_dir = _load(parser, args)
    if command == "collect":
        _collect(settings, data_dir, args.log_level)
    elif command == "replay":
        start, end = _parse_instant(parser, "--from", args.start), _parse_instant(parser, "--to", args.end)
        _replay(parser, settings, data_dir, args, start, end)
    elif command == "report":
        _report(parser, settings, data_dir, args, _parse_instant)
    elif command == "compare":
        start, end = _parse_instant(parser, "--from", args.start), _parse_instant(parser, "--to", args.end)
        _compare(parser, settings, data_dir, args, start, end)


def _collect(settings, data_dir: Path, log_level: str) -> None:
    configure_logging(log_level)
    database = Database.open(data_dir / MEME_DATABASE_NAME)
    http = HttpxJsonClient(min_interval_seconds=settings.request_interval_seconds)
    collector = Collector(settings, http, SnapshotRepository(database))

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for number in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(number, stop.set)
            except (NotImplementedError, ValueError):
                pass
        try:
            await collector.run(stop)
        finally:
            await http.aclose()

    try:
        asyncio.run(main())
    finally:
        stats = getattr(collector, "stats", None)
        logging.getLogger("prediction_engine.memecoin").info("event=memecoin_collect_exit stats=%s", dict(stats or {}))
        database.close()


def _replay(parser, settings, data_dir: Path, args, start: datetime, end: datetime) -> None:
    if end < start:
        parser.error("--to must not be earlier than --from")
    run_id = args.run_id or f"memecoin-{args.strategy}-{start:%Y%m%dT%H%M%S}-{settings_fingerprint(settings)[:8]}"
    target = data_dir / f"{run_id}.db"
    source = _open_source(parser, data_dir)
    try:
        result = run_replay(settings, args.strategy, source, start, end, target_path=target, run_id=run_id)
    except FileExistsError as exc:
        parser.error(f"{exc}; choose another --run-id")
    finally:
        source.connection.close()
    database = Database.open_readonly(target)
    try:
        payload = build_meme_report(database, run_id, settings)
    finally:
        database.connection.close()
    payload["database"] = str(target)
    payload["snapshots"] = result.snapshots
    payload["skipped_malformed"] = result.skipped
    if result.warnings:
        payload["warnings"] = result.warnings
    print(json.dumps(payload, indent=2))


def _find_run_database(data_dir: Path, run_id: str) -> Path | None:
    for candidate in (data_dir / f"{run_id}.db", data_dir / MEME_DATABASE_NAME):
        if not candidate.exists():
            continue
        try:
            database = Database.open_readonly(candidate)
        except RuntimeError:
            continue
        try:
            if database.connection.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone():
                return candidate
        finally:
            database.connection.close()
    return None


def _report(parser, settings, data_dir: Path, args, parse_instant) -> None:
    path = _find_run_database(data_dir, args.run_id)
    if path is None:
        print(json.dumps({"error": f"unknown run: {args.run_id}"}, indent=2))
        return
    database = Database.open_readonly(path)
    try:
        payload = build_meme_report(database, args.run_id, settings)
        strategy = database.connection.execute("SELECT strategy FROM runs WHERE run_id = ?", (args.run_id,)).fetchone()[0]
    finally:
        database.connection.close()
    payload["database"] = str(path)
    if args.rug_rates is not None:
        if args.start is None or args.end is None:
            parser.error("--rug-rates requires --from and --to")
        try:
            rates = [float(part) for part in args.rug_rates.split(",") if part.strip()]
        except ValueError:
            parser.error("--rug-rates must be comma-separated numbers")
        if not rates or any(not 0 <= rate <= 1 for rate in rates):
            parser.error("--rug-rates needs at least one number between 0 and 1")
        start, end = parse_instant(parser, "--from", args.start), parse_instant(parser, "--to", args.end)
        source = _open_source(parser, data_dir)
        try:
            payload["rug_sensitivity"] = rug_sensitivity(settings, strategy.removeprefix("meme:"), source, start, end, rates)
        finally:
            source.connection.close()
        payload["rug_sensitivity_note"] = "all requested rates are listed in request order; none is selected as best"
    print(json.dumps(payload, indent=2))


def _compare(parser, settings, data_dir: Path, args, start: datetime, end: datetime) -> None:
    names = [name.strip() for name in args.strategies.split(",") if name.strip()]
    unknown = [name for name in names if name not in STRATEGY_NAMES]
    if not names or unknown or len(set(names)) != len(names):
        parser.error(f"--strategies needs distinct known names ({', '.join(STRATEGY_NAMES)}); got {args.strategies!r}")
    source = _open_source(parser, data_dir)
    entries = []
    try:
        for name in names:
            trades = run_in_memory(settings, name, source, start, end, run_id=f"compare-{name}")
            summary = summarize_trades(trades, settings)
            entries.append({
                "strategy": name, "positions": summary["positions"], "pnl": summary["pnl"], "costs": summary["costs"],
                "rejections": summary["rejections"], "rug_like": summary["rug_like"], "caveats": summary["caveats"],
            })
    finally:
        source.connection.close()
    print(json.dumps({
        "range": {"from": start.isoformat(), "to": end.isoformat()}, "strategies": entries,
        "assumptions": summarize_trades([], settings)["assumptions"],
        "note": "same recording, settings and costs for every strategy; no strategy is selected as best",
    }, indent=2))
```

Modify `src/prediction_engine/cli.py`: add the import near the other `prediction_engine` imports

```python
from prediction_engine.memecoin.cli import add_memecoin_parser, run_memecoin
```

in `build_parser`, just before `return parser`:

```python
    add_memecoin_parser(commands)
```

and in `main`, before the existing `if args.command == "record":` line:

```python
    if args.command == "memecoin":
        run_memecoin(parser, args)
        return
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_collector.py tests/test_memecoin_cli.py -q`
Expected: PASS. Then run the whole suite: `python3 -m pytest -q` and `ruff check src tests --output-format concise | tail -3` (still exactly the 3 pre-existing warnings; fix import order in the new files with `ruff check --fix` on those files only).

- [ ] **Step 5: Live smoke check (manual, no code)**

```bash
mkdir -p /tmp/meme-smoke
PYTHONPATH=src timeout 240 python3 -m prediction_engine memecoin collect --data-dir /tmp/meme-smoke --log-level INFO 2>&1 | tail -15
sqlite3 /tmp/meme-smoke/memecoin.db "select network, count(*), count(distinct pool_address) from meme_snapshots group by network"
```

Expected: no tracebacks, snapshots stored for both networks, no repeated `rate_limited` lines. Record in `docs/HANDOFF.md` (Task 11) the number of snapshots and the share of malformed items (`stats` in the exit log). If more than 5 % of items are malformed, open a follow-up to relax `parse_pool` for the specific missing field instead of guessing values.

- [ ] **Step 6: Commit**

```bash
git add src/prediction_engine/memecoin src/prediction_engine/cli.py tests/test_memecoin_collector.py tests/test_memecoin_cli.py
git commit -m "Add meme coin collector, HTTP client and CLI commands"
```

---

### Task 10: Labels, judgments table and calibration (V2 hook)

**Files:**
- Create: `src/prediction_engine/memecoin/labels.py`, `judgments.py`, `src/prediction_engine/analysis/calibration.py`
- Test: `tests/test_memecoin_calibration.py`

**Interfaces:**
- Consumes: `PoolSnapshot`, `Database`, table `meme_judgments`.
- Produces:
  - `Label(snapshot_id: int, horizon_seconds: int, forward_return_pct: Decimal | None, rug: bool)` (frozen dataclass)
  - `label_pool(items: Sequence[tuple[int, PoolSnapshot]], horizon_seconds: int, rug_drop: Decimal = Decimal("0.7")) -> list[Label]` (items of ONE pool in receipt order; `forward_return_pct` is the price change to the first snapshot received at least `horizon_seconds` later, `None` when there is none; `rug` is true when any later snapshot inside that horizon, or the available part of it, has liquidity at most `(1 - rug_drop)` of the snapshot's)
  - `Judgment(snapshot_id, model, model_version, state_hash, questions: dict, answers: dict, latency_ms: int | None, computed_at: datetime)`; `JudgmentRepository(database)`: `record(judgment) -> int`, `for_model(model, model_version) -> list[Judgment]`
  - Answer shapes: Noul `{"type": "noul", "probability": float}`; Choice `{"type": "choice", "probabilities": {option: float}}`
  - `calibration_pairs(judgments, labels_by_snapshot: dict[int, Label], question: str, outcome: Callable[[Label], bool | None]) -> list[tuple[float, int]]`
  - `brier_score(pairs)`, `log_loss(pairs, eps=1e-15)`, `reliability_bins(pairs, bins=10) -> list[ReliabilityBin]`, `expected_calibration_error(bins)`, `calibration_report(pairs, bins=10) -> dict` (with a caveat when fewer than `MIN_PAIRS = 100`)

- [ ] **Step 1: Write the failing test**

Create `tests/test_memecoin_calibration.py`:

```python
import math
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, make_snapshot

from prediction_engine.analysis.calibration import (
    MIN_PAIRS,
    brier_score,
    calibration_report,
    expected_calibration_error,
    log_loss,
    reliability_bins,
)
from prediction_engine.memecoin.judgments import Judgment, JudgmentRepository, calibration_pairs
from prediction_engine.memecoin.labels import Label, label_pool
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database
from memecoin_helpers import raw_item


def test_brier_score_by_hand():
    assert brier_score([(1.0, 1), (0.0, 0)]) == 0
    assert brier_score([(0.5, 1), (0.5, 0)]) == 0.25
    assert brier_score([(0.8, 1), (0.8, 0)]) == pytest.approx((0.04 + 0.64) / 2)


def test_log_loss_by_hand_and_clipping():
    assert log_loss([(0.8, 1)]) == pytest.approx(-math.log(0.8))
    assert log_loss([(0.0, 1)]) == pytest.approx(-math.log(1e-15))      # clipped, never infinite
    assert math.isfinite(log_loss([(1.0, 0)]))


def test_empty_inputs_have_no_score():
    assert brier_score([]) is None and log_loss([]) is None
    assert reliability_bins([]) == []
    report = calibration_report([])
    assert report["n"] == 0 and report["brier"] is None and any("pairs" in c for c in report["caveats"])


def test_reliability_bins_and_expected_calibration_error():
    pairs = [(0.1, 0)] * 9 + [(0.1, 1)] + [(0.9, 1)] * 8 + [(0.9, 0)] * 2
    bins = reliability_bins(pairs, bins=10)
    low = next(b for b in bins if b.lower == pytest.approx(0.1))
    high = next(b for b in bins if b.lower == pytest.approx(0.9))
    assert low.count == 10 and low.observed_frequency == pytest.approx(0.1) and low.mean_predicted == pytest.approx(0.1)
    assert high.count == 10 and high.observed_frequency == pytest.approx(0.8)
    assert expected_calibration_error(bins) == pytest.approx((10 * 0.0 + 10 * 0.1) / 20)


def test_probability_one_falls_in_the_last_bin():
    bins = reliability_bins([(1.0, 1)], bins=10)
    assert len(bins) == 1 and bins[0].upper == pytest.approx(1.0)


def test_invalid_probabilities_are_rejected():
    with pytest.raises(ValueError):
        brier_score([(1.2, 1)])
    with pytest.raises(ValueError):
        brier_score([(0.5, 2)])


def test_report_warns_about_small_samples():
    report = calibration_report([(0.5, 1)] * 10)
    assert any(str(MIN_PAIRS) in c for c in report["caveats"])
    assert calibration_report([(0.5, i % 2) for i in range(MIN_PAIRS)])["caveats"] == []


def snaps(*specs):
    return [(i + 1, make_snapshot(at=at, price=price, liquidity=liq)) for i, (at, price, liq) in enumerate(specs)]


def test_forward_return_uses_the_first_snapshot_at_or_after_the_horizon():
    labels = label_pool(snaps((0, "0.01", "9000"), (100, "0.015", "9000"), (300, "0.02", "9000"), (400, "0.04", "9000")), 300)
    assert labels[0].forward_return_pct == Decimal(100)             # 0.01 -> 0.02 at t=300
    assert abs(labels[1].forward_return_pct - Decimal("166.6666666667")) < Decimal("0.0001")   # 0.015 -> 0.04 at t=400
    assert labels[2].forward_return_pct is None and labels[3].forward_return_pct is None
    assert [label.snapshot_id for label in labels] == [1, 2, 3, 4]


def test_rug_label_flags_a_liquidity_collapse_inside_the_horizon():
    labels = label_pool(snaps((0, "0.01", "10000"), (60, "0.001", "2000"), (600, "0.0005", "500")), 300)
    assert labels[0].rug is True and labels[0].forward_return_pct == Decimal(-95)
    assert labels[1].rug is True       # 2000 -> 500 later, still inside the available part of the horizon


def test_no_rug_when_liquidity_holds():
    labels = label_pool(snaps((0, "0.01", "10000"), (120, "0.011", "9000"), (400, "0.012", "9500")), 300)
    assert labels[0].rug is False


def test_labels_never_look_backwards():
    labels = label_pool(snaps((0, "0.01", "1000"), (60, "0.01", "10000")), 30)
    assert labels[0].rug is False, "a liquidity increase later is not a rug"


@pytest.fixture
def database(tmp_path):
    db = Database.open(tmp_path / "m.db")
    yield db
    db.close()


def test_judgments_round_trip_and_join_with_labels(database):
    snapshot_id = SnapshotRepository(database).append("solana", "a", "gt", NOW, raw_item("a"))
    repo = JudgmentRepository(database)
    first = Judgment(
        snapshot_id=snapshot_id, model="jev-latest", model_version="jev-1.13.0", state_hash="abc",
        questions={"rug": {"type": "noul"}}, answers={"rug": {"type": "noul", "probability": 0.8}},
        latency_ms=120, computed_at=NOW + timedelta(hours=1),
    )
    other = first.model_copy(update={"model": "other", "answers": {"rug": {"type": "noul", "probability": 0.1}}})
    repo.record(first)
    repo.record(other)

    loaded = repo.for_model("jev-latest", "jev-1.13.0")
    assert loaded == [first]

    labels = {snapshot_id: Label(snapshot_id, 300, Decimal(-90), True)}
    assert calibration_pairs(loaded, labels, "rug", lambda label: label.rug) == [(0.8, 1)]
    assert calibration_pairs(loaded, {}, "rug", lambda label: label.rug) == []
    assert calibration_pairs(loaded, labels, "missing", lambda label: label.rug) == []
    assert calibration_pairs(loaded, labels, "rug", lambda label: None) == []


def test_choice_answers_are_not_treated_as_noul_pairs(database):
    snapshot_id = SnapshotRepository(database).append("solana", "a", "gt", NOW, raw_item("a"))
    judgment = Judgment(
        snapshot_id=snapshot_id, model="m", model_version="1", state_hash="h", questions={},
        answers={"regime": {"type": "choice", "probabilities": {"up": 0.6, "down": 0.4}}},
        computed_at=NOW,
    )
    labels = {snapshot_id: Label(snapshot_id, 300, Decimal(5), False)}
    assert calibration_pairs([judgment], labels, "regime", lambda label: True) == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_memecoin_calibration.py -q`
Expected: FAIL with `ModuleNotFoundError ... calibration`

- [ ] **Step 3: Write minimal implementation**

Create `src/prediction_engine/analysis/calibration.py`:

```python
"""Calibration metrics for probability judgments: Brier score, log loss, reliability bins, ECE."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

MIN_PAIRS = 100

Pair = tuple[float, int]


def _validate(pairs: Sequence[Pair]) -> None:
    for probability, outcome in pairs:
        if not 0.0 <= probability <= 1.0 or outcome not in (0, 1):
            raise ValueError(f"invalid (probability, outcome) pair: {(probability, outcome)!r}")


def brier_score(pairs: Sequence[Pair]) -> float | None:
    _validate(pairs)
    if not pairs:
        return None
    return sum((probability - outcome) ** 2 for probability, outcome in pairs) / len(pairs)


def log_loss(pairs: Sequence[Pair], eps: float = 1e-15) -> float | None:
    _validate(pairs)
    if not pairs:
        return None
    total = 0.0
    for probability, outcome in pairs:
        clipped = min(max(probability, eps), 1 - eps)
        total += -math.log(clipped if outcome == 1 else 1 - clipped)
    return total / len(pairs)


@dataclass(frozen=True)
class ReliabilityBin:
    lower: float
    upper: float
    count: int
    mean_predicted: float
    observed_frequency: float


def reliability_bins(pairs: Sequence[Pair], bins: int = 10) -> list[ReliabilityBin]:
    """Non-empty bins only. A probability of exactly 1 belongs to the last bin."""
    _validate(pairs)
    grouped: dict[int, list[Pair]] = {}
    for probability, outcome in pairs:
        index = min(int(probability * bins), bins - 1)
        grouped.setdefault(index, []).append((probability, outcome))
    result = []
    for index in sorted(grouped):
        items = grouped[index]
        result.append(ReliabilityBin(
            lower=index / bins, upper=(index + 1) / bins, count=len(items),
            mean_predicted=sum(p for p, _ in items) / len(items),
            observed_frequency=sum(o for _, o in items) / len(items),
        ))
    return result


def expected_calibration_error(bins: Sequence[ReliabilityBin]) -> float | None:
    total = sum(b.count for b in bins)
    if not total:
        return None
    return sum(b.count * abs(b.mean_predicted - b.observed_frequency) for b in bins) / total


def calibration_report(pairs: Sequence[Pair], bins: int = 10) -> dict:
    binned = reliability_bins(pairs, bins)
    caveats = [] if len(pairs) >= MIN_PAIRS else [
        f"only {len(pairs)} pairs (< {MIN_PAIRS}): calibration estimates are unreliable"
    ]
    return {
        "n": len(pairs), "brier": brier_score(pairs), "log_loss": log_loss(pairs),
        "ece": expected_calibration_error(binned), "bins": [asdict(b) for b in binned], "caveats": caveats,
    }
```

Create `src/prediction_engine/memecoin/labels.py`:

```python
"""After-the-fact labels for evaluating decisions. Never available to a decision at its own time."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from .models import PoolSnapshot


@dataclass(frozen=True)
class Label:
    snapshot_id: int
    horizon_seconds: int
    forward_return_pct: Decimal | None
    rug: bool


def label_pool(
    items: Sequence[tuple[int, PoolSnapshot]], horizon_seconds: int, rug_drop: Decimal = Decimal("0.7"),
) -> list[Label]:
    """Label every snapshot of ONE pool (receipt order) by what the following snapshots show."""
    labels: list[Label] = []
    floor_ratio = Decimal(1) - rug_drop
    for index, (snapshot_id, snapshot) in enumerate(items):
        target = snapshot.received_timestamp.timestamp() + horizon_seconds
        forward: Decimal | None = None
        rug = False
        for later_id, later in items[index + 1:]:
            if snapshot.liquidity_usd > 0 and later.liquidity_usd <= snapshot.liquidity_usd * floor_ratio:
                rug = True
            if later.received_timestamp.timestamp() >= target:
                forward = (later.price_usd / snapshot.price_usd - 1) * 100
                break
        labels.append(Label(snapshot_id, horizon_seconds, forward, rug))
    return labels
```

Create `src/prediction_engine/memecoin/judgments.py`:

```python
"""Storage of recorded model judgments (V2 hook). V1 never calls a model.

A judgment is a pure function of its snapshot and is computed in batch afterwards; replay reads the
stored result, so replays stay deterministic and make no API calls.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from pydantic import ConfigDict, Field

from prediction_engine.domain.common import DomainModel
from prediction_engine.storage import Database

from .labels import Label


class Judgment(DomainModel):
    # `model_version` would otherwise collide with pydantic's protected `model_` namespace.
    model_config = ConfigDict(protected_namespaces=())

    snapshot_id: int
    model: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    state_hash: str = Field(min_length=1)
    questions: dict[str, object]
    answers: dict[str, object]
    latency_ms: int | None = None
    computed_at: datetime


class JudgmentRepository:
    def __init__(self, database: Database):
        self.database = database

    def record(self, judgment: Judgment) -> int:
        cursor = self.database.connection.execute(
            """INSERT INTO meme_judgments(snapshot_id, model, model_version, state_hash, judgment_json, computed_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (judgment.snapshot_id, judgment.model, judgment.model_version, judgment.state_hash,
             judgment.model_dump_json(), judgment.computed_at.astimezone(UTC).isoformat()),
        )
        return int(cursor.lastrowid)

    def for_model(self, model: str, model_version: str) -> list[Judgment]:
        rows = self.database.connection.execute(
            "SELECT judgment_json FROM meme_judgments WHERE model = ? AND model_version = ? ORDER BY judgment_id",
            (model, model_version),
        )
        return [Judgment.model_validate_json(row["judgment_json"]) for row in rows]


def calibration_pairs(
    judgments: Sequence[Judgment], labels_by_snapshot: dict[int, Label], question: str,
    outcome: Callable[[Label], bool | None],
) -> list[tuple[float, int]]:
    """(predicted probability, observed outcome) for every Noul answer with a label; others are skipped."""
    pairs: list[tuple[float, int]] = []
    for judgment in judgments:
        answer = judgment.answers.get(question)
        label = labels_by_snapshot.get(judgment.snapshot_id)
        if not isinstance(answer, dict) or answer.get("type") != "noul" or label is None:
            continue
        observed = outcome(label)
        if observed is None:
            continue
        pairs.append((float(answer["probability"]), 1 if observed else 0))
    return pairs
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_memecoin_calibration.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
ruff check --fix src/prediction_engine/analysis/calibration.py src/prediction_engine/memecoin tests/test_memecoin_calibration.py -q
git add src/prediction_engine/analysis/calibration.py src/prediction_engine/memecoin/labels.py src/prediction_engine/memecoin/judgments.py tests/test_memecoin_calibration.py
git commit -m "Add meme coin labels, judgments table and calibration metrics"
```

---

### Task 11: Documentation, state and final verification

**Files:**
- Modify: `README.md`, `docs/HANDOFF.md`, `CLAUDE.md`
- Create: `docs/research/memecoin.md`

**Interfaces:** none (documentation and verification only).

- [ ] **Step 1: Write `docs/research/memecoin.md`**

Content (adapt wording, keep every point): the workflow `collect -> replay -> report -> compare`; that `random_eligible` is the null and any strategy must beat it on a held-out period; how to add a strategy (implement `MemeStrategy` in `memecoin/strategies.py`, register it in `_FACTORIES`, add tests); the assumptions list from `summarize_trades([], settings)["assumptions"]`; the measured GeckoTerminal limits (4th rapid call -> 429, 30 s cache, `pools/multi` up to 30); the V2 plan (record judgments in `meme_judgments`, label with `labels.label_pool`, measure with `analysis/calibration`, compare rules vs rules+judgment vs gated); and the warning that a paper result is not evidence of live profitability (rug rate is an assumption, fills ignore MEV and sandwiching, spot-price exits).

- [ ] **Step 2: Update README, HANDOFF and CLAUDE.md**

README: add a "Meme coin research (paper)" section with the four commands:

```sh
prediction-engine memecoin collect --data-dir data
prediction-engine memecoin replay --strategy new_pool_momentum --from 2026-10-09T00:00:00Z --to 2026-10-10T00:00:00Z
prediction-engine memecoin report --run-id RUN_ID --rug-rates 0,0.1,0.3 --from ... --to ...
prediction-engine memecoin compare --strategies random_eligible,new_pool_momentum,no_trade --from ... --to ...
```

HANDOFF: one bullet at the top of "ESTADO ACTUAL" (Spanish, like the rest): V1 de meme coins implementada (paper), el recolector usa GeckoTerminal (1 request por ciclo, límites medidos), el simulador es de producto constante con tasa de rug como suposición, `random_eligible` es la línea nula, los juicios (V2) solo tienen tabla, etiquetas y calibración. Add the live-smoke numbers from Task 9 Step 5 (snapshots recorded, share of malformed items) and what is NOT verified (fidelity of the reserve approximation, real rug rate, behavior over several days).

CLAUDE.md: add the `memecoin` package, `memecoin.db` and the four commands to the architecture and commands sections (state "Tasks memecoin 1-11 implemented" once true).

- [ ] **Step 3: Full verification**

```bash
python3 -m pytest -q
ruff check src tests --output-format concise | tail -4
git status --short
```

Expected: all tests pass; ruff reports exactly the 3 pre-existing warnings; only intended files are modified. Run the suite three times to rule out ordering flakiness (`for i in 1 2 3; do python3 -m pytest -q | tail -1; done`).

- [ ] **Step 4: End-to-end rehearsal on collected data**

If Task 9 Step 5 produced `/tmp/meme-smoke/memecoin.db`:

```bash
PYTHONPATH=src python3 -m prediction_engine memecoin compare --strategies random_eligible,new_pool_momentum,no_trade \
  --from 2026-10-01T00:00:00Z --to 2030-01-01T00:00:00Z --data-dir /tmp/meme-smoke
```

Expected: valid JSON, three entries in request order, caveats about the tiny sample, no traceback. Do not interpret the numbers: the sample is minutes long.

- [ ] **Step 5: Commit**

```bash
git add README.md docs/HANDOFF.md docs/research/memecoin.md CLAUDE.md
git commit -m "Document the meme coin research environment and record its state"
```

---

## Self-Review

**Spec coverage** (spec section -> task):
- Data sources and measured limits -> Task 1 (settings floors), Task 9 (collector, HTTP client, smoke check).
- Architecture/module layout -> File Structure; Tasks 2-10 create each module.
- Collector (polling cadence, raw storage, failures, malformed, labels computed afterwards) -> Tasks 2, 3, 9, 10.
- Simulator assumptions 1-5 (pool model, costs, latency, rug rate, marking) -> Tasks 4, 6; marking in Task 6 (`finish`) and reported in Task 8 assumptions.
- Ledger in new tables (migration v7) -> Task 3 (`meme_trades`; positions are derived from trades by design, noted below).
- Strategies (momentum, random null, no_trade; calibrate/evaluate on disjoint periods) -> Task 5; the disjoint-period rule is documented in Task 11 (`docs/research/memecoin.md`) and enforced only by convention, as for the Polymarket strategies.
- Evaluation/report (loss tail, rug rate, sensitivity, caveats, no Sharpe, compare without a winner) -> Tasks 8, 9.
- Judgments format, batch computation, calibration, comparator -> Task 10 (V1 defines format and metrics; wiring a model is V2); the rules-vs-judgment comparator is V2 and documented in Task 11.
- Tests (fixtures, hand calculations, determinism, fault injection, no network) -> every task; inline GeckoTerminal-shaped items replace stored fixture files.

Deviations from the spec, stated plainly: (1) positions are not a separate table: they are derived from `meme_trades` (buy/sell/mark rows) because no consumer needs them elsewhere; (2) fixtures are inline builders in `tests/memecoin_helpers.py` instead of files; (3) the compare command lives in `memecoin/cli.py` and does not reuse the Polymarket strategy registry because the strategy interface differs.

**Placeholder scan:** no TBD/TODO steps and no draft assertions left; every test carries its final expectation (hand calculations are in the comments).

**Type consistency:** `PoolSnapshot`, `MemeTrade`, `usd`, `SimConfig`, `Quote`, `Enter`/`Exit`/`OpenPosition`, `MemeEngine(settings, strategy, *, run_id, trades=None)`, `run_replay(..., *, target_path, run_id)`, `run_in_memory(..., *, run_id="memory")`, `summarize_trades(trades, settings)` and `build_meme_report(database, run_id, settings)` are used with identical names and signatures across Tasks 2-10. `Collector._tracked`, `_due_batch`, `_wait` and `stats` are the names the tests use.

**Review Focus coverage:** (1) provider failures -> Task 9 `test_run_survives_rate_limits_and_errors...`, `test_non_list_payload_is_counted_not_fatal`; (2) malformed pool items -> Task 2 parametrized test, Task 7 skip/count tests, Task 9 malformed storage test; (3) zero/tiny liquidity -> Task 4 `test_zero_liquidity_never_divides_by_zero`, Task 6 `test_no_crash_on_zero_liquidity_snapshots`; (4) vanished pools and unsellable exits -> Task 6 `test_open_position_is_marked_at_its_last_snapshot...`, `test_unsellable_position_stays_held...`; (5) empty ranges, identical timestamps, malformed rows -> Task 3 ordering test, Task 6 identical-timestamp test, Task 7 empty-range and skipped-row tests.
