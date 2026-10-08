"""Validated application configuration with safe paper-only defaults."""

import tomllib
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeedSettings(StrictModel):
    timeout_seconds: float = Field(default=10, gt=0, le=120)
    reconnect_initial_seconds: float = Field(default=1, gt=0, le=60)
    reconnect_max_seconds: float = Field(default=30, gt=0, le=600)
    api_key: SecretStr | None = None


class StrategySettings(StrictModel):
    complete_set_enabled: bool = True
    momentum_enabled: bool = True
    momentum_window_seconds: int = Field(default=60, gt=0, le=86400)
    momentum_threshold_bps: float = Field(default=25, ge=0, le=10000)
    minimum_net_edge: float = Field(default=0.02, ge=0)


class RiskLimits(StrictModel):
    max_order_eur: float = Field(default=10, gt=0)
    max_market_exposure_eur: float = Field(default=20, gt=0)
    max_daily_loss_eur: float = Field(default=5, gt=0)
    max_data_age_seconds: float = Field(default=5, gt=0)


class AppConfig(StrictModel):
    mode: Literal["paper"] = "paper"
    assets: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL", "XRP", "DOGE", "HYPE", "BNB"])
    data_dir: Path = Path("data")
    feed: FeedSettings = Field(default_factory=FeedSettings)
    reference_feed: FeedSettings = Field(default_factory=FeedSettings)
    strategy: StrategySettings = Field(default_factory=StrategySettings)
    paper_bankrolls_eur: list[float] = Field(default_factory=lambda: [50, 100])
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
        "feed": {"timeout_seconds", "reconnect_initial_seconds", "reconnect_max_seconds", "api_key"},
        "reference_feed": {"timeout_seconds", "reconnect_initial_seconds", "reconnect_max_seconds", "api_key"},
        "strategy": {"complete_set_enabled", "momentum_enabled", "momentum_window_seconds", "momentum_threshold_bps", "minimum_net_edge"},
        "paper": {"paper_bankrolls_eur"},
        "risk": {"max_order_eur", "max_market_exposure_eur", "max_daily_loss_eur", "max_data_age_seconds"},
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
    environment_key = os.environ.get("REFERENCE_FEED_API_KEY")
    if environment_key and "api_key" not in reference_settings:
        reference_settings["api_key"] = environment_key
    if reference_settings:
        flattened["reference_feed"] = reference_settings
    try:
        return AppConfig.model_validate(flattened)
    except Exception as exc:
        raise ValueError(f"Invalid configuration in {path}: {exc}") from exc
