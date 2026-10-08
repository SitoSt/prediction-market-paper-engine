from pathlib import Path

import pytest
from pydantic import ValidationError

from prediction_engine.config import AppConfig, load_config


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


def test_malformed_config_file_has_clear_error(tmp_path: Path):
    path = tmp_path / "broken.toml"
    path.write_text("[app\nmode = paper")
    with pytest.raises(ValueError, match="Invalid configuration"):
        load_config(path)
