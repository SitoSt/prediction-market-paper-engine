"""Pin exactly one pool per universe token (plan A ruling R6): chosen once, recorded, never changed."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from . import addresses as _addresses
from .dexscreener import DexScreenerClient
from .feed_storage import FeedRepository
from .gecko import CapReached, CoinGeckoClient
from .normalize import parse_dexscreener_pair

NETWORK = "solana"
MAX_PER_CALL = 30


@dataclass
class PinReport:
    pinned: list[str] = field(default_factory=list)
    unpinnable: dict[str, str] = field(default_factory=dict)
    changed: dict[str, tuple[str, str]] = field(default_factory=dict)
    skipped_cap: bool = False
    invalid: int = 0


async def pin_tokens(
    gecko: CoinGeckoClient, dex: DexScreenerClient, repo: FeedRepository, mints: list[str], *, photo_id: int,
    now: datetime, min_liquidity_usd: float, received: datetime,
) -> PinReport:
    """CoinGecko's top pool, base-oriented, deep enough, and usable in DexScreener (ruling P2). At most 30 mints."""
    if len(mints) > MAX_PER_CALL:
        raise ValueError("pin_tokens takes at most 30 mints per call")
    report = PinReport()
    valid = [mint for mint in mints if _addresses.is_valid_address(mint)]
    for mint in mints:
        if mint not in valid:
            report.invalid += 1
            report.unpinnable[mint] = "invalid_address"
            repo.add_pin_event(mint, now, "unpinnable", {"reason": "invalid_address"})
    mints = valid
    if not mints:
        return report
    try:
        found = await gecko.top_pools(mints)
    except CapReached:
        report.skipped_cap = True
        return report
    existing = repo.pins()
    floor = Decimal(str(min_liquidity_usd))
    candidates: dict[str, str] = {}
    for mint in mints:
        choice, pinned = found.get(mint), existing.get(mint)
        if pinned is not None:
            if choice is not None and choice.pool_address != pinned.pool_address:
                report.changed[mint] = (pinned.pool_address, choice.pool_address)
                repo.add_pin_event(mint, now, "pool_changed", {"pinned": pinned.pool_address, "top": choice.pool_address})
            continue
        if choice is None:
            reason = "no_top_pool"
        elif not _addresses.is_valid_address(choice.pool_address):
            report.invalid += 1
            reason = "invalid_address"
        elif not choice.base_is_token:
            reason = "token_not_base"
        elif choice.liquidity_usd is None or choice.liquidity_usd < floor:
            reason = "low_pool_liquidity"
        else:
            candidates[mint] = choice.pool_address
            continue
        report.unpinnable[mint] = reason
        repo.add_pin_event(mint, now, "unpinnable", {"reason": reason})
    if candidates:
        items: dict[str, dict] = {}
        for item in await dex.pairs(sorted(set(candidates.values()))):
            if isinstance(item, dict) and isinstance(item.get("pairAddress"), str):
                items[item["pairAddress"]] = item
        for mint, pool in candidates.items():
            snapshot = parse_dexscreener_pair(items.get(pool), received)
            if snapshot is None or snapshot.token_address != mint:
                report.unpinnable[mint] = "dex_unusable"
                repo.add_pin_event(mint, now, "unpinnable", {"reason": "dex_unusable", "pool": pool})
            else:
                repo.pin(mint, NETWORK, pool, photo_id, now)
                report.pinned.append(mint)
    return report
