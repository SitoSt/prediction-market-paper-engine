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
    try:
        return AppConfig.model_validate(flattened)
    except Exception as exc:
        raise ValueError(f"Invalid configuration in {path}: {exc}") from exc
