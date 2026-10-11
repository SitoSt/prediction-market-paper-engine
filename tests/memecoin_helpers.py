"""Shared builders for meme coin tests."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from prediction_engine.memecoin.models import PoolSnapshot, PoolWindow

NOW = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
WINDOW_KEYS = ("m5", "m15", "h1", "h6", "h24")


def raw_item(
    address: str = "pool-1", *, price: str = "0.01", liquidity: str = "20000",
    created_at: str = "2026-10-09T11:50:00Z", buys: int = 10, sells: int = 2,
    change: str = "10", volume: str = "500", base_token: str | None = None, quote_token: str | None = None,
) -> dict:
    """A GeckoTerminal-shaped pool item. The default pool is 10 minutes old at NOW."""
    item = {
        "id": f"solana_{address}",
        "type": "pool",
        "attributes": {
            "address": address,
            "name": f"{address} / SOL",
            "base_token_price_usd": price,
            "reserve_in_usd": liquidity,
            "pool_created_at": created_at,
            "fdv_usd": "100000",
            "price_change_percentage": {key: change for key in WINDOW_KEYS},
            "transactions": {key: {"buys": buys, "sells": sells, "buyers": buys, "sellers": sells} for key in WINDOW_KEYS},
            "volume_usd": {key: volume for key in WINDOW_KEYS},
        },
    }
    if base_token is not None:
        item["relationships"] = {
            "base_token": {"data": {"id": f"solana_{base_token}", "type": "token"}},
            "quote_token": {"data": {"id": f"solana_{quote_token or 'quote'}", "type": "token"}},
        }
    return item


def make_snapshot(
    *, network: str = "solana", pool: str = "pool-1", at: float = 0, price: str = "0.01",
    liquidity: str = "20000", created_ago: float = 600, buys: int = 10, sells: int = 2, change: str = "10",
    token: str | None = None,
) -> PoolSnapshot:
    """A snapshot received `at` seconds after NOW for a pool created `created_ago` seconds before NOW."""
    window = PoolWindow(buys=buys, sells=sells, volume_usd=Decimal(500), price_change_pct=Decimal(change))
    return PoolSnapshot(
        network=network, pool_address=pool, token_address=token, name=f"{pool} / SOL",
        pool_created_at=NOW - timedelta(seconds=created_ago), price_usd=Decimal(price),
        liquidity_usd=Decimal(liquidity), fdv_usd=Decimal(100000),
        windows={"m5": window, "m15": window, "h1": window},
        source="test", received_timestamp=NOW + timedelta(seconds=at),
    )


def dex_item(
    address: str = "pair-1", *, base: str = "MintA", price: str | None = "0.5", liquidity: float | None = 250000.0,
    created_ms: int | None = 1_700_000_000_000,
) -> dict:
    """A DexScreener-shaped pair (latest/dex/pairs/solana/...)."""
    windows = ("m5", "h1", "h6", "h24")
    return {
        "chainId": "solana", "dexId": "raydium", "pairAddress": address,
        "baseToken": {"address": base, "symbol": "AAA"}, "quoteToken": {"address": "So11111111111111111111111111111111111111112", "symbol": "SOL"},
        "priceUsd": price, "priceNative": "0.004", "liquidity": {"usd": liquidity, "base": 1000.0, "quote": 20.0},
        "pairCreatedAt": created_ms, "fdv": 1000000,
        "txns": {key: {"buys": 10, "sells": 5} for key in windows},
        "volume": {key: 1000.0 for key in windows}, "priceChange": {key: 1.5 for key in windows},
    }
