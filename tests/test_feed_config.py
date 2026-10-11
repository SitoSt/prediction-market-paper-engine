import pytest

from prediction_engine.config import MemecoinSettings, load_config


def test_feed_defaults_are_the_a_priori_values():
    settings = MemecoinSettings()
    assert settings.universe_refresh_seconds == 21600
    assert (settings.universe_min_age_days, settings.universe_min_liquidity_usd) == (14, 50000)
    assert settings.universe_min_volume_24h_usd == 100000
    assert settings.universe_min_holders is None            # pending preregistration
    assert "stable" in settings.universe_excluded_tags and "lst" in settings.universe_excluded_tags
    assert "So11111111111111111111111111111111111111112" in settings.universe_excluded_mints
    assert settings.dex_requests_per_minute == 60 and settings.rate_limit_cooldown_seconds == 60
    assert settings.secondary_monthly_call_cap == 8000 and settings.secondary_daily_call_cap == 266
    assert settings.jupiter_api_key is None and settings.coingecko_demo_api_key is None


def test_keys_come_from_the_environment_and_stay_secret(monkeypatch):
    monkeypatch.setenv("JUPITER_API_KEY", "jup-secret-value")
    monkeypatch.setenv("COINGECKO_DEMO_API_KEY", "cg-secret-value")
    settings = load_config(None).memecoin
    assert settings.jupiter_api_key.get_secret_value() == "jup-secret-value"
    assert settings.coingecko_demo_api_key.get_secret_value() == "cg-secret-value"
    text = repr(settings) + str(settings)
    assert "jup-secret-value" not in text and "cg-secret-value" not in text


def test_toml_value_wins_over_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("JUPITER_API_KEY", "from-env")
    path = tmp_path / "c.toml"
    path.write_text('[memecoin]\njupiter_api_key = "from-toml"\n')
    assert load_config(path).memecoin.jupiter_api_key.get_secret_value() == "from-toml"


@pytest.mark.parametrize("field, value", [
    ("dex_requests_per_minute", 0), ("dex_requests_per_minute", 301), ("miss_threshold", 0),
    ("sweep_interval_seconds", 10), ("position_poll_seconds", 5), ("secondary_monthly_call_cap", -1),
    ("secondary_monthly_call_cap", 10001), ("secondary_daily_call_cap", -1),
])
def test_out_of_range_feed_values_are_rejected(field, value):
    with pytest.raises(ValueError):
        MemecoinSettings(**{field: value})
