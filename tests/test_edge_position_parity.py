"""Plan D task 8: the offline evaluator must reproduce `MemeEngineV2` trade by trade on a one-row-per-slot series."""

import random
from decimal import Decimal

import pytest
from edge_parity_helpers import assert_parity
from edge_position_helpers import row
from slot_helpers import BASE

D = Decimal
COSTS = {"dex_fee_rate": 0.005, "network_fee_sol": 0.0002, "account_deposit_sol": 0.00149}


def series(prices, **kwargs):
    return [row(k, price, **kwargs) for k, price in enumerate(prices)]


@pytest.mark.parametrize("costs", [{}, COSTS], ids=["no_costs", "all_costs"])
@pytest.mark.parametrize(("name", "prices", "reasons"), [
    ("stop_capped", ["1.00", "1.00", "0.89", "0.97"], ("stop_loss",)),
    ("stop_gap_through", ["1.00", "1.00", "0.89", "0.70"], ("stop_loss",)),
    ("partial_trailing", ["1.00", "1.00", "1.16", "1.20", "1.07", "1.10"], ("partial", "trailing_stop")),
    ("partial_break_even", ["1.00", "1.00", "1.16", "1.16", "0.99", "0.99"], ("partial", "break_even_stop")),
    ("cap", ["1.00", "1.00", "1.60", "1.55"], ("cap",)),
    ("partial_then_cap", ["1.00", "1.00", "1.16", "1.16", "1.70", "1.70"], ("partial", "cap")),
])
def test_exit_scenarios(name, prices, reasons, costs):
    result, _ = assert_parity(series(prices), 0, **costs)
    assert result.reasons == reasons


def test_max_hold_and_max_hold_after_a_partial():
    plain, _ = assert_parity(series(["1.00"] * 9), 0, plan_max_hold_seconds=1200, **COSTS)
    after, _ = assert_parity(
        series(["1.00", "1.00", "1.16"] + ["1.16"] * 8), 0, plan_max_hold_seconds=1200,
        plan_max_hold_after_partial_seconds=1800, **COSTS,
    )
    assert plain.reasons == ("max_hold",) and after.reasons == ("partial", "max_hold")


def test_entry_and_exit_decided_on_the_same_snapshot():
    # a 12.5 % price impact puts the plan stop (0.9 x quote price) above the entry row's own price, so the stop is
    # decided on the fill row itself and filled on the next one
    rows = series(["1.00", "1.00", "1.00"], liquidity="40")
    result, _ = assert_parity(rows, 0, max_size_liquidity_fraction=1, **COSTS)
    assert result.reasons == ("stop_loss",) and result.legs[1].slot == result.legs[0].slot + 1


@pytest.mark.parametrize(("prices", "overrides", "reject"), [
    (["1.00", "1.0501", "1.0501"], {}, "price_deviation"),
    (["1.00", "1.00"], {"max_slippage": 0.01, "max_size_liquidity_fraction": 1}, "slippage"),
    (["1.00", "1.00"], {}, "no_entry"),
])
def test_rejections(prices, overrides, reject):
    liquidity = "100" if reject == "slippage" else "100000"
    rows = series(prices, liquidity=liquidity)
    if reject == "no_entry":
        rows = rows[:1]
    result, _ = assert_parity(rows, 0, **overrides)
    assert result.reject_reason == reject


def test_liquidity_cap_and_missing_rate_reject_at_the_decision():
    capped, _ = assert_parity(series(["1.00", "1.00"], liquidity="200"), 0)
    no_rate, _ = assert_parity(series(["1.00", "1.00"], rate="0"), 0)
    assert (capped.reject_reason, no_rate.reject_reason) == ("size_over_liquidity_cap", "no_sol_price")


def test_a_buy_whose_row_comes_after_the_grace_expires():
    rows = [row(0), row(3)]
    result, _ = assert_parity(rows, 0)
    assert result.reject_reason == "no_snapshot_after_latency"


def test_the_grace_limit_is_inclusive_to_the_second():
    # decided 5 s into the slot, due 10 s, grace 600 s: a row at exactly 610 s fills, one at 611 s expires
    on_the_limit, _ = assert_parity([row(0, offset=5), row(2, offset=10)], 0)
    one_second_late, _ = assert_parity([row(0, offset=5), row(2, offset=11)], 0)
    assert on_the_limit.legs[0].slot == row(2).slot
    assert one_second_late.reject_reason == "no_snapshot_after_latency"


def test_pool_rug_sticks_the_position_and_the_deposit_is_lost():
    rows = series(["1.00", "1.00", "0.80", "0.80"])
    result, engine = assert_parity(rows, 0, rug_mode="pool", operator_rug_rate=1, **COSTS)
    assert result.reasons == ("unsellable",) and result.ret == result.ret_if_rugged
    assert engine.positions[0].stuck


def test_a_stale_rate_on_the_sell_row_uses_the_last_valid_one():
    rows = [row(0), row(1), row(2, "1.60"), row(3, "1.60", rate="0")]
    result, _ = assert_parity(rows, 0, **COSTS)
    assert result.reasons == ("cap",) and "rate_fallback" in result.flags and result.legs[-1].sol_usd == D(100)


def test_a_position_open_when_the_series_ends_matches_the_engine_fills():
    open_flat, engine = assert_parity(series(["1.00", "1.00", "1.01", "1.00"]), 0, **COSTS)
    pending, _ = assert_parity(series(["1.00", "1.00", "0.80"]), 0, **COSTS)
    assert open_flat.status == "open_at_end" and pending.status == "open_at_end"
    assert [t.reason for t in engine.trades if t.side == "mark"] == ["open_at_end"]


def test_a_decision_in_the_middle_of_a_longer_series():
    rows = series(["1.00", "1.10", "1.00", "1.00", "0.85", "0.85", "0.85"])
    result, _ = assert_parity(rows, 2, **COSTS)
    assert result.reasons == ("stop_loss",) and result.entry_slot == rows[3].slot


def walk(seed):
    """A random one-pool series (price jumps, liquidity, rate, offsets, skipped slots) and random engine settings."""
    rng = random.Random(seed)
    price, rows, k = D("1.00"), [], 0
    vol = rng.choice([0.01, 0.04, 0.08, 0.14])
    for _ in range(rng.randint(30, 90)):
        price = max(D("0.05"), (price * D(str(round(1 + rng.uniform(-vol, vol * 1.3), 4)))).quantize(D("0.000001")))
        if rng.random() < 0.05:
            price = max(D("0.05"), (price * D(str(rng.choice(["0.6", "1.7"])))).quantize(D("0.000001")))
        rows.append(row(
            k, str(price), liquidity=str(rng.choice([30, 300, 5000, 60000, 150000, 400000, 400000])),
            rate=str(rng.choice([90, 100, 100, 110, 125])), offset=rng.randint(0, 299),
        ))
        k += rng.choice([1] * 10 + [2, 3])
    overrides = {
        "latency_seconds": rng.choice([5, 60, 150, 299]), "operator_rug_rate": rng.choice([0, 0, 0, 0, 0.3]),
        "seed": rng.randint(0, 5), "max_size_liquidity_fraction": rng.choice([0.01, 0.1, 1]),
        "max_slippage": rng.choice([0.05, 0.15, 0.5]), "dex_fee_rate": rng.choice([0, 0.005, 0.01]),
        "network_fee_sol": rng.choice([0, 0.0002]), "account_deposit_sol": rng.choice([0, 0.00149]),
        "plan_max_hold_seconds": rng.choice([1800, 3600, 14400]),
    }
    overrides["plan_max_hold_after_partial_seconds"] = overrides["plan_max_hold_seconds"] * 2
    return rows, rng.choice(rows[:-1]).slot - BASE, overrides


def test_two_hundred_random_walks_match_the_engine_bit_by_bit():
    seen, rejects, flags = set(), set(), set()
    for seed in range(200):
        rows, k, overrides = walk(20261012 + seed)
        rug_mode = "pool" if overrides["operator_rug_rate"] else "entry"
        result, _ = assert_parity(rows, k, rug_mode=rug_mode, **overrides)
        seen.update(result.reasons)
        rejects.add(result.reject_reason)
        flags |= result.flags
    # the walks must actually exercise the plan, otherwise the equality above proves little
    assert {"stop_loss", "partial", "trailing_stop", "break_even_stop", "cap", "max_hold"} <= seen
    assert {"price_deviation", "size_over_liquidity_cap", "slippage", "no_snapshot_after_latency"} <= rejects
    assert {"stop_gap", "capped_stop", "partial", "rug_pool"} <= flags
