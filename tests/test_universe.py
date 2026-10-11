import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.universe import UniverseReason as R
from prediction_engine.memecoin.universe import evaluate_token

NOW = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
SETTINGS = MemecoinSettings()


def token(**overrides):
    base = {
        "id": "MintX", "symbol": "XXX", "liquidity": 80000, "holderCount": 5000, "tags": ["verified", "meme"],
        "firstPool": {"id": "P", "createdAt": "2026-08-01T00:00:00Z"},
        "stats24h": {"buyVolume": 90000, "sellVolume": 60000},
        "audit": {"mintAuthorityDisabled": True, "freezeAuthorityDisabled": True},
    }
    base.update(overrides)
    return base


def test_a_good_token_passes_with_no_reasons():
    result = evaluate_token(token(), NOW, SETTINGS)
    assert result.passed and result.reasons == () and result.symbol == "XXX"
    assert result.age_days == pytest.approx(71.5, abs=0.1) and result.volume_24h_usd == 150000.0


@pytest.mark.parametrize("overrides, reason", [
    ({"firstPool": {"id": "P", "createdAt": "2026-10-05T00:00:00Z"}}, R.TOO_YOUNG),
    ({"firstPool": None}, R.NO_FIRST_POOL),
    ({"liquidity": 49999}, R.LOW_LIQUIDITY),
    ({"liquidity": None}, R.NO_LIQUIDITY_DATA),
    ({"stats24h": {"buyVolume": 10, "sellVolume": 10}}, R.LOW_VOLUME),
    ({"stats24h": None}, R.NO_VOLUME_DATA),
    ({"audit": {"mintAuthorityDisabled": False, "freezeAuthorityDisabled": True}}, R.MINT_AUTHORITY_ACTIVE),
    ({"audit": {"mintAuthorityDisabled": True}}, R.FREEZE_AUTHORITY_ACTIVE),     # unknown is not disabled
    ({"audit": None}, R.MINT_AUTHORITY_ACTIVE),
    ({"tags": ["verified", "stable"]}, R.EXCLUDED_TAG),
    ({"id": "So11111111111111111111111111111111111111112"}, R.EXCLUDED_MINT),
])
def test_each_failure_has_its_stable_reason(overrides, reason):
    result = evaluate_token(token(**overrides), NOW, SETTINGS)
    assert not result.passed and reason.value in result.reasons


def test_a_token_missing_nearly_everything_fails_without_raising():
    result = evaluate_token({"id": "Bare"}, NOW, SETTINGS)
    assert not result.passed and result.mint == "Bare" and result.liquidity_usd is None and result.holder_count is None


def test_the_holder_rule_is_off_by_default_and_applies_when_set():
    no_holders = token(holderCount=None)
    assert evaluate_token(no_holders, NOW, SETTINGS).passed
    strict = MemecoinSettings(universe_min_holders=1000)
    assert R.HOLDERS_UNKNOWN.value in evaluate_token(no_holders, NOW, strict).reasons
    assert R.FEW_HOLDERS.value in evaluate_token(token(holderCount=10), NOW, strict).reasons
    assert evaluate_token(token(holderCount=2000), NOW, strict).passed


def test_the_real_sample_is_evaluated_without_errors():
    sample = json.loads(Path("tests/fixtures/jupiter_verified_sample.json").read_text())
    results = [evaluate_token(item, NOW, SETTINGS) for item in sample]
    assert len(results) == len(sample) and any(r.passed for r in results) and not all(r.passed for r in results)


@pytest.mark.parametrize("tags", [5, "stable", {"a": 1}, None])
def test_malformed_tags_never_raise_and_a_string_is_not_a_list(tags):
    result = evaluate_token(token(tags=tags), NOW, SETTINGS)
    assert result.tags == () and result.passed


def test_nan_liquidity_fails_instead_of_passing():
    result = evaluate_token(token(liquidity=float("nan")), NOW, SETTINGS)
    assert not result.passed and R.NO_LIQUIDITY_DATA.value in result.reasons


@pytest.mark.parametrize("value", [float("inf"), 10**400])
def test_non_finite_or_huge_volume_never_raises(value):
    result = evaluate_token(token(stats24h={"buyVolume": value, "sellVolume": 1}), NOW, SETTINGS)
    assert not result.passed and R.NO_VOLUME_DATA.value in result.reasons
