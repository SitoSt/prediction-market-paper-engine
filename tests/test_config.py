from pathlib import Path

import pytest
from pydantic import ValidationError

from prediction_engine.config import AppConfig, RiskLimits, load_config


def test_defaults_are_paper_with_supported_assets_and_bankrolls():
    config = AppConfig()
    assert config.mode == "paper"
    assert config.assets == ["BTC", "ETH", "SOL", "XRP", "DOGE", "HYPE", "BNB"]
    assert config.paper_bankrolls_eur == [50, 100]


def test_load_config_reads_toml(tmp_path: Path):
    config_file = tmp_path / "config.toml"
    config_file.write_text('[app]\nmode="paper"\n[storage]\ndata_dir="custom-data"\n')
    config = load_config(config_file)
    assert config.data_dir == Path("custom-data")


def test_checked_in_example_config_loads():
    path = Path(__file__).parents[1] / "config" / "example.toml"
    config = load_config(path)
    assert config.feed.timeout_seconds == 10
    assert config.strategy.momentum_threshold_bps == 25
    assert config.risk.max_order_eur == 10
    assert config.max_book_age_seconds == 5


def test_paper_max_book_age_seconds_defaults_and_loads(tmp_path: Path):
    assert AppConfig().max_book_age_seconds == 5

    config_file = tmp_path / "paper.toml"
    config_file.write_text("[paper]\nmax_book_age_seconds = 2.5\n")
    assert load_config(config_file).max_book_age_seconds == 2.5


def test_risk_limits_cover_every_configurable_gate():
    risk = AppConfig().risk
    assert risk.max_order_eur == 10
    assert risk.max_market_exposure_eur == 20
    assert risk.max_aggregate_exposure_eur == 40
    assert risk.max_daily_loss_eur == 5
    assert risk.max_drawdown_eur == 10
    assert risk.max_data_age_seconds == 5
    assert risk.minimum_net_edge == 0.02
    assert risk.max_spread == 0.05
    assert risk.max_slippage == 0.02
    assert risk.min_book_depth == 0


def test_risk_toml_accepts_new_limits_and_rejects_unknown_keys(tmp_path: Path):
    config_file = tmp_path / "risk.toml"
    config_file.write_text("[risk]\nmax_drawdown_eur = 7.5\nmax_spread = 0.03\nmin_book_depth = 10\n")
    config = load_config(config_file)
    assert config.risk.max_drawdown_eur == 7.5
    assert config.risk.max_spread == 0.03
    assert config.risk.min_book_depth == 10

    bad = tmp_path / "bad-risk.toml"
    bad.write_text("[risk]\nmax_order_euros = 10\n")
    with pytest.raises(ValueError, match="unknown key"):
        load_config(bad)


def test_risk_market_exposure_may_not_exceed_aggregate():
    with pytest.raises(ValidationError):
        RiskLimits(max_market_exposure_eur=50, max_aggregate_exposure_eur=40)


@pytest.mark.parametrize("value", ["live", "LIVE", "production"])
def test_unknown_execution_modes_are_rejected(value):
    with pytest.raises(ValidationError):
        AppConfig(mode=value)


def test_config_rejects_live_execution_keys():
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"mode": "paper", "live_trading": True})


def test_credentials_are_optional_and_redacted_from_repr():
    config = AppConfig(reference_feed={"api_key": "secret-value"})
    assert "secret-value" not in repr(config)


def test_reference_feed_credential_can_be_supplied_by_environment(monkeypatch):
    monkeypatch.setenv("REFERENCE_FEED_API_KEY", "environment-secret")
    config = load_config(None)
    assert config.reference_feed.api_key is not None
    assert config.reference_feed.api_key.get_secret_value() == "environment-secret"


def test_reference_feed_secret_and_passphrase_can_be_supplied_by_environment(monkeypatch):
    monkeypatch.setenv("REFERENCE_FEED_API_SECRET", "environment-secret")
    monkeypatch.setenv("REFERENCE_FEED_API_PASSPHRASE", "environment-passphrase")
    config = load_config(None)
    assert config.reference_feed.api_secret is not None
    assert config.reference_feed.api_secret.get_secret_value() == "environment-secret"
    assert config.reference_feed.api_passphrase is not None
    assert config.reference_feed.api_passphrase.get_secret_value() == "environment-passphrase"


def test_reference_feed_credentials_from_toml_are_redacted_from_repr(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[reference_feed]\napi_key = "key-value"\napi_secret = "secret-value"\napi_passphrase = "passphrase-value"\n'
    )
    config = load_config(path)
    assert config.reference_feed.api_secret.get_secret_value() == "secret-value"
    assert config.reference_feed.api_passphrase.get_secret_value() == "passphrase-value"
    for value in ("key-value", "secret-value", "passphrase-value"):
        assert value not in repr(config)
        assert value not in repr(config.reference_feed)


def test_unknown_reference_feed_keys_are_rejected(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text("[reference_feed]\napi_signing_key = \"x\"\n")
    with pytest.raises(ValueError, match="unknown key"):
        load_config(path)


def test_malformed_config_file_has_clear_error(tmp_path: Path):
    path = tmp_path / "broken.toml"
    path.write_text("[app\nmode = paper")
    with pytest.raises(ValueError, match="Invalid configuration"):
        load_config(path)
