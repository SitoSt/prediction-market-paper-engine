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
