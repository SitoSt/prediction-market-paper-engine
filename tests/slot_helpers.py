"""Builders for slot-grid tests. NOW (12:00 UTC) is slot-aligned, so slot k starts k * 300 s after NOW."""

from memecoin_helpers import NOW, make_snapshot

from prediction_engine.memecoin.slots import slot_of

BASE = slot_of(NOW)


def at_slot(k: int, *, offset: float = 0, mint: str = "MintA", pool: str = "pool-1", price: str = "1.00",
            liquidity: str = "100000"):
    return make_snapshot(pool=pool, at=k * 300 + offset, price=price, liquidity=liquidity, token=mint)


def history(slots, *, mint: str = "MintA", pool: str = "pool-1", price: str = "1.00", liquidity: str = "100000"):
    return [at_slot(k, mint=mint, pool=pool, price=price, liquidity=liquidity) for k in slots]
