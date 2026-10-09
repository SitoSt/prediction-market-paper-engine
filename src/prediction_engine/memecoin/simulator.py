"""Deterministic constant-product execution for paper meme coin trades.

Assumptions (reported with every result): the quote-side reserve is half the pool's USD liquidity
and the base reserve follows from the spot price; every order is quoted against its own snapshot
(no reserve carry-over between orders); the DEX fee is charged on the input for buys and on the
output for sells; sells are never rejected for slippage. A snapshot cannot reveal a honeypot, so
`is_unsellable` assigns it from a configured rate with a hash of the seed and pool id.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext

from prediction_engine.config import MemecoinSettings

from .models import PoolSnapshot, usd

CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)
ZERO = Decimal(0)
ONE = Decimal(1)
TWO = Decimal(2)


@dataclass(frozen=True)
class SimConfig:
    dex_fee_rate: Decimal
    network_fee_usd: Decimal
    max_slippage: Decimal
    rug_rate: Decimal
    seed: int

    @classmethod
    def from_settings(cls, settings: MemecoinSettings) -> SimConfig:
        return cls(
            dex_fee_rate=usd(settings.dex_fee_rate), network_fee_usd=usd(settings.network_fee_usd),
            max_slippage=usd(settings.max_slippage), rug_rate=usd(settings.rug_rate), seed=settings.seed,
        )


@dataclass(frozen=True)
class Quote:
    accepted: bool
    reason: str | None
    quantity: Decimal
    usd_amount: Decimal
    price_usd: Decimal | None
    fee_usd: Decimal
    network_fee_usd: Decimal
    impact: Decimal | None


def _rejected(reason: str, usd_amount: Decimal, impact: Decimal | None = None) -> Quote:
    return Quote(False, reason, ZERO, usd_amount, None, ZERO, ZERO, impact)


def quote_buy(snapshot: PoolSnapshot, usd_spend: Decimal, cfg: SimConfig) -> Quote:
    with localcontext(CONTEXT):
        quote_reserve = snapshot.liquidity_usd / TWO
        if quote_reserve <= 0 or usd_spend <= 0:
            return _rejected("no_liquidity", usd_spend)
        base_reserve = quote_reserve / snapshot.price_usd
        fee = usd_spend * cfg.dex_fee_rate
        swap_in = usd_spend - fee
        impact = swap_in / quote_reserve
        if impact > cfg.max_slippage:
            return _rejected("slippage", usd_spend, impact)
        tokens = base_reserve * swap_in / (quote_reserve + swap_in)
        return Quote(True, None, tokens, usd_spend, swap_in / tokens, fee, cfg.network_fee_usd, impact)


def quote_sell(snapshot: PoolSnapshot, tokens: Decimal, cfg: SimConfig) -> Quote:
    with localcontext(CONTEXT):
        quote_reserve = snapshot.liquidity_usd / TWO
        if tokens <= 0:
            return _rejected("no_liquidity", ZERO)
        if quote_reserve <= 0:
            return Quote(True, None, tokens, ZERO, ZERO, ZERO, cfg.network_fee_usd, ONE)
        base_reserve = quote_reserve / snapshot.price_usd
        gross = quote_reserve * tokens / (base_reserve + tokens)
        fee = gross * cfg.dex_fee_rate
        impact = tokens / (base_reserve + tokens)
        return Quote(True, None, tokens, gross - fee, gross / tokens, fee, cfg.network_fee_usd, impact)


def is_unsellable(network: str, pool_address: str, cfg: SimConfig) -> bool:
    """Deterministic honeypot/rug assignment: the same seed and pool always give the same answer."""
    digest = hashlib.sha256(f"{cfg.seed}|{network}|{pool_address}".encode()).hexdigest()
    draw = Decimal(int(digest[:8], 16)) / Decimal(2**32)
    return draw < cfg.rug_rate
