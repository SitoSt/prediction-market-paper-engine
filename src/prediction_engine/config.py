"""Validated application configuration with safe paper-only defaults."""

import tomllib
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeedSettings(StrictModel):
    timeout_seconds: float = Field(default=10, gt=0, le=120)
    reconnect_initial_seconds: float = Field(default=1, gt=0, le=60)
    reconnect_max_seconds: float = Field(default=30, gt=0, le=600)
    # Market-feed only: seconds between re-discovery passes (5-minute markets rotate).
    discovery_interval_seconds: float = Field(default=60, gt=0, le=3600)
    api_key: SecretStr | None = None


class ReferenceFeedSettings(FeedSettings):
    api_secret: SecretStr | None = None
    api_passphrase: SecretStr | None = None


class StrategySettings(StrictModel):
    complete_set_enabled: bool = True
    # Momentum benchmark keys: experimental placeholders for a strategy that is
    # NOT proven. Threshold calibration must use intervals separate from the
    # held-out evaluation interval in the replay/report workflow (Tasks 11–12).
    momentum_enabled: bool = True
    momentum_window_seconds: int = Field(default=60, gt=0, le=86400)
    momentum_threshold_bps: float = Field(default=25, gt=0, le=10000)
    momentum_delay_ms: int = Field(default=0, ge=0)
    momentum_max_price_age_ms: int = Field(default=5000, gt=0)
    momentum_max_entry_price: float = Field(default=0.99, gt=0, le=1.0)
    momentum_intent_ttl_seconds: int = Field(default=30, gt=0)
    minimum_net_edge: float = Field(default=0.02, ge=0)
    complete_set_max_size: float = Field(default=5, gt=0)
    complete_set_size_step: float = Field(default=1, gt=0)
    complete_set_execution_reserve: float = Field(default=0.005, ge=0)
    complete_set_risk_reserve: float = Field(default=0.01, ge=0)
    complete_set_max_book_age_seconds: float = Field(default=5, gt=0)
    complete_set_intent_ttl_seconds: int = Field(default=30, gt=0)

    @model_validator(mode="after")
    def validate_complete_set_sizes(self):
        if self.complete_set_size_step > self.complete_set_max_size:
            raise ValueError("complete_set_size_step must not exceed complete_set_max_size")
        return self


class RiskLimits(StrictModel):
    max_order_eur: float = Field(default=10, gt=0)
    max_market_exposure_eur: float = Field(default=20, gt=0)
    max_aggregate_exposure_eur: float = Field(default=40, gt=0)
    max_daily_loss_eur: float = Field(default=5, gt=0)
    max_drawdown_eur: float = Field(default=10, gt=0)
    max_data_age_seconds: float = Field(default=5, gt=0)
    minimum_net_edge: float = Field(default=0.02, ge=0)
    max_spread: float = Field(default=0.05, ge=0)
    max_slippage: float = Field(default=0.02, ge=0)
    min_book_depth: float = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_exposure_hierarchy(self):
        if self.max_market_exposure_eur > self.max_aggregate_exposure_eur:
            raise ValueError("max_market_exposure_eur must not exceed max_aggregate_exposure_eur")
        return self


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
    max_rug_risk: float = Field(default=0.35, ge=0, le=1)           # agent-gated: skip pools judged riskier than this
    min_enter_probability: float = Field(default=0.5, gt=0, le=1)   # agent-gated: minimum verdict.enter to buy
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
    # operator v2 strategies (plan A2): thresholds are constants in memecoin/slots.py and strategies_v2.py
    v2_null_seed: int | None = None    # NO default on purpose: fixed in the v2 preregistration commit
    # operator v2 feed (plan B; Solana only; a-priori starting values, never swept)
    jupiter_api_key: SecretStr | None = None
    coingecko_demo_api_key: SecretStr | None = None
    universe_refresh_seconds: int = Field(default=21600, ge=60)
    universe_min_age_days: float = Field(default=14, ge=0)
    universe_min_liquidity_usd: float = Field(default=50000, ge=0)
    universe_min_volume_24h_usd: float = Field(default=100000, ge=0)
    universe_min_holders: int | None = Field(default=None, ge=0)   # PENDING preregistration: None = rule off (holders still stored)
    universe_excluded_tags: list[str] = Field(default_factory=lambda: [
        "stable", "lst", "original-lst", "stocks", "xstocks", "prestocks", "equities", "ondo", "rwa", "commodities",
        "pre-ipo", "yb", "yield", "jup-lend-earn", "duplicate", "internal", "deprecated",
    ])
    universe_excluded_mints: list[str] = Field(default_factory=lambda: ["So11111111111111111111111111111111111111112"])
    reference_sol_pool: str = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
    reference_max_age_seconds: int = Field(default=900, gt=0)
    sweep_interval_seconds: float = Field(default=300, ge=30)
    position_poll_seconds: float = Field(default=30, ge=10)
    dex_requests_per_minute: float = Field(default=60, gt=0, le=300)
    rate_limit_cooldown_seconds: float = Field(default=60, ge=1)
    failure_cooldown_seconds: float = Field(default=60, ge=1)      # a pool whose batch just failed waits behind the others
    secondary_monthly_call_cap: int = Field(default=8000, ge=0, le=10000)    # CoinGecko Demo allows 10,000 calls per month
    secondary_daily_call_cap: int = Field(default=266, ge=0)       # about 8,000 / 30: a bad day cannot eat the month
    miss_threshold: int = Field(default=3, ge=1)
    verification_window_seconds: int = Field(default=1800, gt=0)
    verification_backoff_seconds: float = Field(default=60, gt=0)
    dead_liquidity_usd: float = Field(default=100, ge=0)
    coverage_slot_seconds: int = Field(default=300, ge=30)
    coverage_max_age_seconds: int = Field(default=600, gt=0)
    # operator v2 (plan C): unseen positions (spec §8.4); a-priori starting values, PENDING the v2 preregistration
    unverified_close_seconds: int = Field(default=86400, gt=0)      # from the start of verification to the last sale
    unverified_surcharge: float = Field(default=0.30, ge=0, lt=1)   # conservative haircut on the last confirmed price

    @field_validator("reference_sol_pool")
    @classmethod
    def validate_reference_pool(cls, value: str) -> str:
        from prediction_engine.memecoin import addresses

        if not addresses.is_valid_address(value):
            raise ValueError("reference_sol_pool must be a base58 Solana address (32 to 44 characters)")
        return value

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
        if self.plan_cap_pct <= self.plan_partial_at_pct:
            raise ValueError("plan_cap_pct must exceed plan_partial_at_pct")
        if self.entry_size_sol > self.capital_sol:
            raise ValueError("entry_size_sol must not exceed capital_sol")
        if self.cash_reserve_sol >= self.capital_sol:
            raise ValueError("cash_reserve_sol must be below capital_sol")
        if self.plan_max_hold_after_partial_seconds < self.plan_max_hold_seconds:
            raise ValueError("plan_max_hold_after_partial_seconds must not be below plan_max_hold_seconds")
        return self


class AppConfig(StrictModel):
    mode: Literal["paper"] = "paper"
    assets: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL", "XRP", "DOGE", "HYPE", "BNB"])
    data_dir: Path = Path("data")
    feed: FeedSettings = Field(default_factory=FeedSettings)
    reference_feed: ReferenceFeedSettings = Field(default_factory=ReferenceFeedSettings)
    strategy: StrategySettings = Field(default_factory=StrategySettings)
    paper_bankrolls_eur: list[float] = Field(default_factory=lambda: [50, 100])
    max_book_age_seconds: float = Field(default=5, gt=0)
    risk: RiskLimits = Field(default_factory=RiskLimits)
    latency_ms: int = Field(default=500, ge=0, le=60000)
    memecoin: MemecoinSettings = Field(default_factory=MemecoinSettings)

    @field_validator("assets")
    @classmethod
    def validate_assets(cls, value: list[str]) -> list[str]:
        supported = {"BTC", "ETH", "SOL", "XRP", "DOGE", "HYPE", "BNB"}
        normalized = [asset.upper() for asset in value]
        if not normalized or any(asset not in supported for asset in normalized):
            raise ValueError("assets must be a non-empty list of supported symbols")
        if len(set(normalized)) != len(normalized):
            raise ValueError("assets must not contain duplicates")
        return normalized

    @field_validator("paper_bankrolls_eur")
    @classmethod
    def validate_bankrolls(cls, value: list[float]) -> list[float]:
        if not value or any(amount <= 0 for amount in value):
            raise ValueError("paper bankrolls must be positive amounts")
        return value


def load_config(path: Path | None) -> AppConfig:
    """Load TOML configuration, or return defaults when no path is given."""
    if path is None:
        raw = {}
    else:
        try:
            with path.open("rb") as file:
                raw = tomllib.load(file)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ValueError(f"Invalid configuration in {path}: {exc}") from exc

    # TOML examples group related options for readability; the public model stays flat.
    sections = {
        "app": {"mode", "assets", "latency_ms"},
        "storage": {"data_dir"},
        "feed": {"timeout_seconds", "reconnect_initial_seconds", "reconnect_max_seconds", "discovery_interval_seconds", "api_key"},
        "reference_feed": {"timeout_seconds", "reconnect_initial_seconds", "reconnect_max_seconds", "api_key", "api_secret", "api_passphrase"},
        "strategy": {"complete_set_enabled", "momentum_enabled", "momentum_window_seconds", "momentum_threshold_bps", "momentum_delay_ms", "momentum_max_price_age_ms", "momentum_max_entry_price", "momentum_intent_ttl_seconds", "minimum_net_edge", "complete_set_max_size", "complete_set_size_step", "complete_set_execution_reserve", "complete_set_risk_reserve", "complete_set_max_book_age_seconds", "complete_set_intent_ttl_seconds"},
        "paper": {"paper_bankrolls_eur", "max_book_age_seconds"},
        "risk": {"max_order_eur", "max_market_exposure_eur", "max_aggregate_exposure_eur", "max_daily_loss_eur", "max_drawdown_eur", "max_data_age_seconds", "minimum_net_edge", "max_spread", "max_slippage", "min_book_depth"},
        "memecoin": set(MemecoinSettings.model_fields),
    }
    flattened: dict = {}
    for key, value in raw.items():
        if key in sections:
            allowed = sections[key]
            if not isinstance(value, dict):
                raise ValueError(f"Invalid configuration in {path}: [{key}] must be a table")
            unknown = set(value) - allowed
            if unknown:
                raise ValueError(f"Invalid configuration in {path}: unknown key(s) in [{key}]: {', '.join(sorted(unknown))}")
            if key in {"app", "storage", "paper"}:
                flattened.update(value)
            else:
                flattened[key] = value
        else:
            flattened[key] = value
    reference_settings = dict(flattened.get("reference_feed", {}))
    for environment_name, settings_key in (
        ("REFERENCE_FEED_API_KEY", "api_key"),
        ("REFERENCE_FEED_API_SECRET", "api_secret"),
        ("REFERENCE_FEED_API_PASSPHRASE", "api_passphrase"),
    ):
        environment_value = os.environ.get(environment_name)
        if environment_value and settings_key not in reference_settings:
            reference_settings[settings_key] = environment_value
    if reference_settings:
        flattened["reference_feed"] = reference_settings
    memecoin_settings = dict(flattened.get("memecoin", {}))
    for environment_name, settings_key in (
        ("JUPITER_API_KEY", "jupiter_api_key"), ("COINGECKO_DEMO_API_KEY", "coingecko_demo_api_key"),
    ):
        environment_value = os.environ.get(environment_name)
        if environment_value:
            memecoin_settings.setdefault(settings_key, environment_value)
    if memecoin_settings:
        flattened["memecoin"] = memecoin_settings
    try:
        return AppConfig.model_validate(flattened)
    except Exception as exc:
        raise ValueError(f"Invalid configuration in {path}: {exc}") from exc
