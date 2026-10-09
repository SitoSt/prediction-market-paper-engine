from decimal import Decimal

import pytest
from memecoin_helpers import make_snapshot

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.simulator import (
    SimConfig,
    is_unsellable,
    quote_buy,
    quote_sell,
)


def cfg(**overrides):
    fields = {
        "dex_fee_rate": Decimal("0.005"), "network_fee_usd": Decimal("0.05"),
        "max_slippage": Decimal("0.15"), "rug_rate": Decimal(0), "seed": 0,
    }
    fields.update(overrides)
    return SimConfig(**fields)


def close(a, b, tolerance="1e-9"):
    return abs(Decimal(a) - Decimal(b)) < Decimal(tolerance)


def test_buy_matches_the_hand_calculation():
    # liquidity 2000 -> Q = 1000; price 0.01 -> B = 100000; spend 10 -> fee 0.05, swap_in 9.95
    quote = quote_buy(make_snapshot(liquidity="2000", price="0.01"), Decimal(10), cfg())
    assert quote.accepted and quote.reason is None
    assert quote.fee_usd == Decimal("0.05")
    assert quote.network_fee_usd == Decimal("0.05")
    assert quote.usd_amount == Decimal(10)
    assert quote.impact == Decimal("0.00995")
    assert close(quote.quantity, "985.1973", "0.001")        # 100000 * 9.95 / 1009.95
    assert close(quote.price_usd, "0.0100995", "1e-12")      # (Q + swap_in) / B


def test_buy_over_the_slippage_tolerance_is_rejected():
    quote = quote_buy(make_snapshot(liquidity="2000"), Decimal(400), cfg())   # impact 398 / 1000
    assert not quote.accepted and quote.reason == "slippage"
    assert quote.quantity == 0 and quote.impact == Decimal("0.398")


def test_buy_at_exactly_the_tolerance_is_accepted():
    # swap_in = 150 * (1 - 0) -> impact 0.15 with zero fee and Q = 1000
    quote = quote_buy(make_snapshot(liquidity="2000"), Decimal(150), cfg(dex_fee_rate=Decimal(0)))
    assert quote.accepted and quote.impact == Decimal("0.15")


def test_zero_liquidity_never_divides_by_zero():
    snapshot = make_snapshot(liquidity="0")
    assert quote_buy(snapshot, Decimal(10), cfg()).reason == "no_liquidity"
    sell = quote_sell(snapshot, Decimal(1000), cfg())
    assert sell.accepted and sell.usd_amount == 0 and sell.impact == 1


def test_non_positive_orders_are_rejected():
    assert quote_buy(make_snapshot(), Decimal(0), cfg()).reason == "no_liquidity"


def test_sell_matches_the_hand_calculation():
    # Q = 1000, B = 100000, sell 1000 tokens: gross = 1000*1000/101000 = 9.90099..., fee 0.5% of gross
    quote = quote_sell(make_snapshot(liquidity="2000", price="0.01"), Decimal(1000), cfg())
    assert quote.accepted
    assert close(quote.fee_usd, "0.0495049505", "1e-9")
    assert close(quote.usd_amount, "9.8514851485", "1e-9")
    assert close(quote.impact, Decimal(1000) / Decimal(101000))
    assert close(quote.price_usd, "0.00990099", "1e-8")


def test_sell_is_never_rejected_for_slippage_even_in_a_thin_pool():
    quote = quote_sell(make_snapshot(liquidity="20", price="0.01"), Decimal(1_000_000), cfg())
    assert quote.accepted and quote.impact > Decimal("0.9")
    assert 0 <= quote.usd_amount < Decimal(10)


def test_quotes_ignore_the_ambient_decimal_context():
    import decimal

    with decimal.localcontext() as ambient:
        ambient.prec = 3
        quote = quote_buy(make_snapshot(liquidity="2000"), Decimal(10), cfg())
    assert quote.impact == Decimal("0.00995")


def test_unsellable_assignment_is_deterministic_and_respects_the_extremes():
    assert not any(is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal(0))) for i in range(200))
    assert all(is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal(1))) for i in range(200))
    first = [is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal("0.3"), seed=7)) for i in range(50)]
    again = [is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal("0.3"), seed=7)) for i in range(50)]
    assert first == again
    other_seed = [is_unsellable("solana", f"p{i}", cfg(rug_rate=Decimal("0.3"), seed=8)) for i in range(50)]
    assert first != other_seed


def test_unsellable_share_tracks_the_configured_rate():
    flags = [is_unsellable("base", f"pool-{i}", cfg(rug_rate=Decimal("0.1"))) for i in range(3000)]
    assert 0.07 < sum(flags) / len(flags) < 0.13


def test_sim_config_from_settings_converts_floats_exactly():
    config = SimConfig.from_settings(MemecoinSettings(dex_fee_rate=0.003, rug_rate=0.2, seed=5))
    assert config.dex_fee_rate == Decimal("0.003") and config.rug_rate == Decimal("0.2") and config.seed == 5


@pytest.mark.parametrize("liquidity", ["1", "1e-9", "1000000000000"])
def test_extreme_liquidity_values_are_handled(liquidity):
    snapshot = make_snapshot(liquidity=liquidity)
    quote_buy(snapshot, Decimal(10), cfg())
    quote_sell(snapshot, Decimal(10), cfg())
