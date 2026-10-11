import random
from decimal import Decimal

import pytest
from slot_helpers import at_slot, history

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.engine_v2 import MemeEngineV2
from prediction_engine.memecoin.slots import preload_start
from prediction_engine.memecoin.strategies import build_strategy_v2

RATE = Decimal(150)
SETTINGS = MemecoinSettings(v2_null_seed=3)


MINTS = tuple(f"M{k}" for k in range(20))     # 20 mints so the 1-in-2016 null draw fires after T (6 hits)


def universe(_at):
    return frozenset(MINTS) | {"MintA"}


def rate(_snapshot):
    return RATE


def engine_for(name):
    strategy = build_strategy_v2(name, SETTINGS, universe=universe, sol_usd=rate)
    return MemeEngineV2(SETTINGS, strategy, run_id="r", sol_usd=rate), strategy


def test_a_breakout_becomes_a_filled_buy_sized_by_the_engine():
    engine, strategy = engine_for("breakout_24h")
    for snapshot in history(range(300)) + [at_slot(300, price="1.02"), at_slot(300, offset=30, price="1.02")]:
        engine.process(snapshot)
    buys = [t for t in engine.trades if t.side == "buy"]
    assert [(t.status, t.reason) for t in buys] == [("filled", "breakout_24h")]
    assert buys[0].decided_at == strategy.signals[0].decided_at       # the join key of plan C
    assert buys[0].pool_address == strategy.signals[0].pool_address
    assert buys[0].usd_amount > 0                                     # Enter.usd = 0 is ignored


def test_no_trade_keeps_the_portfolio_at_exactly_its_capital():
    engine, _ = engine_for("no_trade")
    for snapshot in history(range(300)) + [at_slot(300, price="1.50")]:
        engine.process(snapshot)
    engine.finish()
    assert engine.trades == [] and engine.locked_sol == 0
    assert engine.cash_sol == Decimal(str(SETTINGS.capital_sol))


def walk():
    rng = random.Random(11)
    out = []
    for mint in MINTS:
        price = Decimal("1.00")
        for k in range(1200):
            price = (price * Decimal(str(round(rng.uniform(0.95, 1.06), 4)))).quantize(Decimal("0.000001"))
            if rng.random() < 0.03:
                continue
            out.append(at_slot(k, mint=mint, price=str(price)))
            if rng.random() < 0.5:
                out.append(at_slot(k, mint=mint, offset=30, price=str(price * 2)))   # tier-0 repeat: ignored
    out.sort(key=lambda snapshot: snapshot.received_timestamp)
    return out


@pytest.mark.parametrize("name", ["breakout_24h", "dip_reversion", "random_eligible_v2"])
def test_replay_from_t_reproduces_a_continuous_run(name):
    snaps = walk()
    full = build_strategy_v2(name, SETTINGS, universe=universe)
    for snapshot in snaps:
        full.on_snapshot(snapshot, [])
    t = at_slot(800, offset=10).received_timestamp
    replay = build_strategy_v2(name, SETTINGS, universe=universe)
    replay.prime(s for s in snaps if preload_start(t) <= s.received_timestamp < t)
    for snapshot in snaps:
        if snapshot.received_timestamp >= t:
            replay.on_snapshot(snapshot, [])
    expected = [record for record in full.signals if record.decided_at >= t]
    assert replay.signals == expected
    assert expected                                     # the walk must make every strategy fire after T
