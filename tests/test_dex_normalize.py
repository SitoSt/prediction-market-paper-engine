import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from memecoin_helpers import NOW, dex_item, raw_item

from prediction_engine.memecoin.normalize import (
    DEX_SOURCE,
    parse_dexscreener_pair,
    parse_snapshot,
)
from prediction_engine.memecoin.replay import load_snapshots
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database


def test_a_good_pair_becomes_a_snapshot_with_the_token_and_the_dex_windows():
    snapshot = parse_dexscreener_pair(dex_item("pair-1", base="MintA", price="0.5", liquidity=250000.0), NOW)
    assert (snapshot.network, snapshot.pool_address, snapshot.token_address) == ("solana", "pair-1", "MintA")
    assert snapshot.price_usd == Decimal("0.5") and snapshot.liquidity_usd == Decimal("250000.0")
    assert snapshot.source == DEX_SOURCE and snapshot.received_timestamp == NOW
    assert set(snapshot.windows) == {"m5", "h1", "h6", "h24"}                 # no m15 in DexScreener
    assert snapshot.pool_created_at == datetime.fromtimestamp(1_700_000_000, UTC)


@pytest.mark.parametrize("change", [
    {"priceUsd": None}, {"priceUsd": "0"}, {"priceUsd": "abc"}, {"liquidity": None}, {"liquidity": {"usd": None}},
    {"liquidity": {"usd": True}}, {"pairCreatedAt": None}, {"pairCreatedAt": 0}, {"chainId": "base"},
    {"pairAddress": ""}, {"baseToken": {"address": ""}}, {"txns": {"m5": {"buys": 1, "sells": 1}}},
])
def test_unusable_pairs_return_none_and_never_raise(change):
    item = dex_item()
    item.update(change)
    assert parse_dexscreener_pair(item, NOW) is None


def test_a_missing_h6_window_is_tolerated_but_a_missing_h24_is_not():
    item = dex_item()
    del item["txns"]["h6"]
    assert set(parse_dexscreener_pair(item, NOW).windows) == {"m5", "h1", "h24"}
    item = dex_item()
    del item["volume"]["h24"]
    assert parse_dexscreener_pair(item, NOW) is None


def test_garbage_is_unusable():
    for junk in (None, [], "x", 3, {}):
        assert parse_dexscreener_pair(junk, NOW) is None


def test_the_real_sample_parses():
    sample = json.loads(Path("tests/fixtures/dexscreener_pairs_sample.json").read_text())
    parsed = [parse_dexscreener_pair(item, NOW) for item in sample]
    assert parsed and all(snapshot is not None for snapshot in parsed)


def test_the_dispatcher_picks_the_parser_by_source():
    assert parse_snapshot("dexscreener", dex_item(), "solana", NOW).source == "dexscreener"
    assert parse_snapshot("geckoterminal", raw_item("p1"), "solana", NOW).source == "geckoterminal"
    assert parse_snapshot("unknown", raw_item("p1"), "solana", NOW) is None
    assert parse_snapshot("geckoterminal", dex_item(), "solana", NOW) is None       # wrong shape for the source


def test_v1_replay_reads_only_geckoterminal_rows(tmp_path):
    db = Database.open(tmp_path / "m.db")
    repo = SnapshotRepository(db)
    repo.append("solana", "p1", "geckoterminal", NOW, raw_item("p1"))
    repo.append("solana", "pair-1", "dexscreener", NOW + timedelta(seconds=1), dex_item("pair-1"))
    repo.append("solana", "p1", "geckoterminal", NOW + timedelta(seconds=2), raw_item("p1"))
    loaded = list(load_snapshots(db, NOW - timedelta(seconds=1), NOW + timedelta(seconds=10)))
    assert [s.pool_address for s in loaded] == ["p1", "p1"]
    assert [row.source for row in repo.iter_range(NOW, NOW + timedelta(seconds=10), source="dexscreener")] == ["dexscreener"]
    db.close()


@pytest.mark.parametrize("mutate", [
    lambda i: i.update(txns=[1]),
    lambda i: i.update(volume="x"),
    lambda i: i.update(priceChange=[1]),
    lambda i: i["volume"].update(h24=10**400),
    lambda i: i["txns"]["h24"].update(buys=float("inf")),
    lambda i: i["txns"]["h24"].update(buys=True),
    lambda i: i["txns"]["h24"].update(buys=1.9),
    lambda i: i["txns"]["h24"].update(sells="5"),
    lambda i: i["priceChange"].update(h24=10**400),
    lambda i: i.update(liquidity={"usd": 10**400}),
])
def test_malformed_mandatory_data_returns_none_and_never_raises(mutate):
    item = dex_item()
    mutate(item)
    assert parse_dexscreener_pair(item, NOW) is None


@pytest.mark.parametrize("mutate", [
    lambda i: i["txns"].update(m5=[1]),
    lambda i: i["volume"].update(h1="x"),
    lambda i: i["priceChange"].update(h6=10**400),
    lambda i: i["txns"]["m5"].update(buys=float("inf")),
    lambda i: i["txns"]["m5"].update(buys=True),
    lambda i: i["txns"]["h1"].update(buys=1.9),
    lambda i: i["txns"]["h6"].update(sells="5"),
])
def test_a_malformed_optional_window_is_skipped_and_the_pair_stays_usable(mutate):
    item = dex_item()
    mutate(item)
    snapshot = parse_dexscreener_pair(item, NOW)
    assert snapshot is not None and "h24" in snapshot.windows and len(snapshot.windows) == 3


def test_only_h24_is_mandatory():
    item = dex_item()
    for field in ("txns", "volume", "priceChange"):
        for key in ("m5", "h1", "h6"):
            del item[field][key]
    assert set(parse_dexscreener_pair(item, NOW).windows) == {"h24"}
    item = dex_item()
    for field in ("txns", "volume", "priceChange"):
        del item[field]["m5"]
    assert set(parse_dexscreener_pair(item, NOW).windows) == {"h1", "h6", "h24"}


def test_malformed_h24_makes_the_pair_unusable():
    item = dex_item()
    item["txns"]["h24"] = [1]
    assert parse_dexscreener_pair(item, NOW) is None


def test_missing_symbols_fall_back_to_addresses_in_the_name():
    item = dex_item()
    item["baseToken"].pop("symbol")
    item["quoteToken"].pop("symbol")
    assert parse_dexscreener_pair(item, NOW).name == "MintA/So11111111111111111111111111111111111111112"


@pytest.mark.parametrize("change", [
    {"priceUsd": "1e999999"}, {"priceUsd": "1e-999999"}, {"priceUsd": "1e31"}, {"priceUsd": "1e-31"},
    {"liquidity": {"usd": 1e308}}, {"liquidity": {"usd": 1e31}}, {"fdv": 1e308}, {"fdv": 1e31},
])
def test_numbers_outside_the_sane_range_make_the_pair_unusable_and_never_raise(change):
    item = dex_item()
    item.update(change)
    assert parse_dexscreener_pair(item, NOW) is None


def test_numbers_at_the_edge_of_the_range_are_accepted():
    item = dex_item(price="1e-30", liquidity=0.0)
    item["fdv"] = 1e30
    assert parse_dexscreener_pair(item, NOW) is not None
