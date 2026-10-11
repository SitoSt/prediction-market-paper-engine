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

    assert parse_pool(raw_item(), "solana", datetime(2026, 10, 9, 12, 0)) is None  # noqa: DTZ001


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


def test_parse_pool_reads_the_base_token_from_relationships():
    item = raw_item("pool-9", base_token="MintAAA", quote_token="So11111111111111111111111111111111111111112")
    snapshot = parse_pool(item, "solana", NOW)
    assert snapshot.token_address == "MintAAA"


def test_parse_pool_without_relationships_has_no_token():
    assert parse_pool(raw_item("pool-9"), "solana", NOW).token_address is None
