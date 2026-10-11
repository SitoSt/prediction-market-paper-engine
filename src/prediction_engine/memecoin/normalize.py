"""Turn a GeckoTerminal pool item into a validated `PoolSnapshot`, or None when it is unusable."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from .models import PoolSnapshot, PoolWindow

SOURCE = "geckoterminal"
WINDOWS = ("m5", "m15", "h1")


def _decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _base_token(item: dict, network: str) -> str | None:
    data = ((item.get("relationships") or {}).get("base_token") or {}).get("data")
    token_id = data.get("id") if isinstance(data, dict) else None
    prefix = f"{network}_"
    if isinstance(token_id, str) and token_id.startswith(prefix) and len(token_id) > len(prefix):
        return token_id[len(prefix):]
    return None


def _window(attributes: dict, key: str) -> PoolWindow | None:
    transactions = (attributes.get("transactions") or {}).get(key)
    volume = _decimal((attributes.get("volume_usd") or {}).get(key))
    change = _decimal((attributes.get("price_change_percentage") or {}).get(key))
    if not isinstance(transactions, dict) or volume is None or volume < 0 or change is None:
        return None
    try:
        return PoolWindow(
            buys=int(transactions["buys"]), sells=int(transactions["sells"]), volume_usd=volume, price_change_pct=change,
        )
    except (KeyError, TypeError, ValueError):
        return None


def parse_pool(item: object, network: str, received: datetime, source: str = SOURCE) -> PoolSnapshot | None:
    """Return a snapshot, or None for any malformed item. Never raises."""
    if not isinstance(item, dict):
        return None
    attributes = item.get("attributes")
    if not isinstance(attributes, dict):
        return None
    address = attributes.get("address")
    created = attributes.get("pool_created_at")
    price = _decimal(attributes.get("base_token_price_usd"))
    liquidity = _decimal(attributes.get("reserve_in_usd"))
    if not isinstance(address, str) or not address or not isinstance(created, str):
        return None
    if price is None or price <= 0 or liquidity is None or liquidity < 0:
        return None
    try:
        created_at = datetime.fromisoformat(created)
    except ValueError:
        return None
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    windows: dict[str, PoolWindow] = {}
    for key in WINDOWS:
        window = _window(attributes, key)
        if window is None:
            return None
        windows[key] = window
    fdv = _decimal(attributes.get("fdv_usd"))
    try:
        return PoolSnapshot(
            network=network, pool_address=address, token_address=_base_token(item, network),
            name=str(attributes.get("name") or address),
            pool_created_at=created_at, price_usd=price, liquidity_usd=liquidity,
            fdv_usd=fdv if fdv is not None and fdv >= 0 else None, windows=windows,
            source=source, received_timestamp=received,
        )
    except ValueError:
        return None


DEX_SOURCE = "dexscreener"
# Only h24 is guaranteed: DexScreener omits m5/h1/h6 for quiet pools and they flicker in and out.
DEX_REQUIRED_WINDOWS = ("h24",)
DEX_OPTIONAL_WINDOWS = ("m5", "h1", "h6")


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if Decimal(str(value)).is_finite() else None
    except (ValueError, OverflowError, InvalidOperation):
        return None


def _sane(value: Decimal) -> bool:
    """Provider numbers are untrusted: reject absurd magnitudes (same bound as the CoinGecko parser)."""
    return value.is_finite() and (value == 0 or abs(value.adjusted()) <= 30)


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _section(item: dict, name: str, key: str) -> object:
    section = item.get(name)
    return section.get(key) if isinstance(section, dict) else None


def _dex_window(item: dict, key: str) -> PoolWindow | None:
    transactions = _section(item, "txns", key)
    volume = _number(_section(item, "volume", key))
    change = _number(_section(item, "priceChange", key))
    if not isinstance(transactions, dict) or volume is None or volume < 0 or change is None:
        return None
    buys, sells = _count(transactions.get("buys")), _count(transactions.get("sells"))
    if buys is None or sells is None:
        return None
    try:
        return PoolWindow(
            buys=buys, sells=sells, volume_usd=Decimal(str(volume)), price_change_pct=Decimal(str(change)),
        )
    except (TypeError, ValueError, OverflowError, InvalidOperation):
        return None


def parse_dexscreener_pair(item: object, received: datetime) -> PoolSnapshot | None:
    """Return a snapshot, or None when the pair lacks anything the engine needs. Never raises.

    Only the h24 window is mandatory; m5, h1 and h6 are included when they parse and skipped otherwise.
    Strategies for this universe must read windows with `.get(...)`: V1 strategies index windows["m5"]
    and must not be run on DexScreener snapshots.
    """
    if not isinstance(item, dict) or item.get("chainId") != "solana":
        return None
    address = item.get("pairAddress")
    base = item.get("baseToken") if isinstance(item.get("baseToken"), dict) else {}
    token = base.get("address")
    price = _decimal(item.get("priceUsd")) if isinstance(item.get("priceUsd"), str) else None
    liquidity_raw = item.get("liquidity")
    liquidity = _number(liquidity_raw.get("usd")) if isinstance(liquidity_raw, dict) else None
    created_ms = item.get("pairCreatedAt")
    if not isinstance(address, str) or not address or not isinstance(token, str) or not token:
        return None
    if price is None or price <= 0 or liquidity is None or liquidity < 0:
        return None
    fdv = _number(item.get("fdv"))
    if not _sane(price) or not _sane(Decimal(str(liquidity))) or (fdv is not None and not _sane(Decimal(str(fdv)))):
        return None
    if isinstance(created_ms, bool) or not isinstance(created_ms, int) or created_ms <= 0:
        return None
    windows: dict[str, PoolWindow] = {}
    for key in DEX_REQUIRED_WINDOWS:
        window = _dex_window(item, key)
        if window is None:
            return None
        windows[key] = window
    for key in DEX_OPTIONAL_WINDOWS:
        window = _dex_window(item, key)
        if window is not None:
            windows[key] = window
    quote = item.get("quoteToken") if isinstance(item.get("quoteToken"), dict) else {}
    try:
        return PoolSnapshot(
            network="solana", pool_address=address, token_address=token,
            name=f"{base.get('symbol') or token}/{quote.get('symbol') or quote.get('address') or address}",
            pool_created_at=datetime.fromtimestamp(created_ms / 1000, UTC), price_usd=price,
            liquidity_usd=Decimal(str(liquidity)), fdv_usd=Decimal(str(fdv)) if fdv is not None and fdv >= 0 else None,
            windows=windows, source=DEX_SOURCE, received_timestamp=received,
        )
    except (ValueError, OverflowError, OSError):
        return None


def parse_snapshot(source: str, raw: object, network: str, received: datetime) -> PoolSnapshot | None:
    if source == SOURCE:
        return parse_pool(raw, network, received, source)
    if source == DEX_SOURCE:
        return parse_dexscreener_pair(raw, received)
    return None
