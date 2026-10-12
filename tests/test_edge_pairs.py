"""Pairs of the offline evaluation: lock by strategy and mint, validity, censoring, exclusion bias and the per-signal difference."""

import inspect
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from edge_pair_helpers import END, RUG_RATES, at_hours, closed, pair_input, rejected
from slot_helpers import BASE

from prediction_engine.memecoin.edge import stats
from prediction_engine.memecoin.edge.stats import (
    PairDiff,
    SignalPair,
    build_pair_diffs,
    classify_pairs,
    exclusion_stats,
    state_counts,
)
from prediction_engine.memecoin.slots import slot_start

D = Decimal
SLOTS_PER_HOUR = 12


def slot_at(hours):
    return BASE + int(hours * SLOTS_PER_HOUR)


def states(inputs, **kwargs):
    return {pair.entry.record.signal_id: pair.state for pair in classify_pairs(inputs, end_at=END, **kwargs)}


def test_the_default_of_the_minimum_valid_shadows_is_ten():
    assert inspect.signature(build_pair_diffs).parameters["min_shadows"].default == 10   # the preregistration test reads it
    assert stats.MIN_VALID_SHADOWS == 10


# ------------------------------------------------------------------------------------------- lock by strategy and mint

def test_a_signal_inside_the_lock_of_its_mint_is_locked_and_a_locked_one_never_extends_the_lock():
    first = pair_input("mintY", slot=slot_at(0), signal=closed("0.1", entry_at=at_hours(0.1), exit_at=at_hours(3)))
    inside = pair_input("mintY", slot=slot_at(10), signal=closed("0.1", entry_at=at_hours(10.1), exit_at=at_hours(40)))
    just_before = pair_input("mintY", slot=slot_at(26.9), signal=closed("0.1", entry_at=at_hours(27), exit_at=at_hours(28)))
    after = pair_input("mintY", slot=slot_at(27.1), signal=closed("0.1", entry_at=at_hours(27.2), exit_at=at_hours(29)))
    result = states([after, inside, first, just_before])                      # input order does not matter
    assert [result[p.entry.record.signal_id] for p in (first, inside, just_before, after)] == [
        "valid", "locked", "locked", "valid"]                                    # locked until 3 h + 24 h = 27 h


def test_the_lock_is_per_mint_and_a_rejected_signal_does_not_lock():
    a = pair_input("mintY", slot=slot_at(0), signal=rejected())
    b = pair_input("mintY", slot=slot_at(1), signal=closed("0.1", entry_at=at_hours(1.1), exit_at=at_hours(2)))
    other = pair_input("mintZ", slot=slot_at(1.5), signal=closed("0.1", entry_at=at_hours(1.6), exit_at=at_hours(2)))
    result = states([a, b, other])
    assert [result[p.entry.record.signal_id] for p in (a, b, other)] == ["signal_no_entry", "valid", "valid"]


def test_a_thin_universe_signal_that_entered_still_holds_its_coin():
    thin = pair_input("mintY", slot=slot_at(0), status="thin_universe", shadows=0,
                      signal=closed("0.1", entry_at=at_hours(0.1), exit_at=at_hours(3)))
    again = pair_input("mintY", slot=slot_at(5), signal=closed("0.1", entry_at=at_hours(5.1), exit_at=at_hours(6)))
    result = states([thin, again])
    assert [result[p.entry.record.signal_id] for p in (thin, again)] == ["thin_universe", "locked"]


def test_a_position_that_never_closed_locks_the_coin_for_the_rest_of_the_range():
    open_one = pair_input("mintY", slot=slot_at(0), signal=closed("0.1", entry_at=at_hours(0.1), exit_at=at_hours(1)))
    open_one = replace(open_one, signal=replace(open_one.signal, exit_at=None))
    later = pair_input("mintY", slot=slot_at(500), signal=closed("0.1", entry_at=at_hours(500), exit_at=at_hours(501)))
    assert states([open_one, later])[later.entry.record.signal_id] == "locked"


def test_without_lock_every_entry_counts():
    a = pair_input("mintY", slot=slot_at(0), signal=closed("0.1", entry_at=at_hours(0.1), exit_at=at_hours(3)))
    b = pair_input("mintY", slot=slot_at(5), signal=closed("0.1", entry_at=at_hours(5.1), exit_at=at_hours(6)))
    assert set(states([a, b], lock=False).values()) == {"valid"}
    assert list(states([a, b]).values()) == ["valid", "locked"]


def test_ties_in_time_are_ordered_by_signal_id():
    a = pair_input("mintY", strategy="breakout_24h", slot=slot_at(0), signal=closed("0.1", exit_at=at_hours(3)))
    b = pair_input("mintY", strategy="dip_reversion", slot=slot_at(0), signal=closed("0.1", exit_at=at_hours(3)))
    pairs = classify_pairs([b, a], end_at=END)
    assert [p.entry.record.signal_id for p in pairs] == sorted(p.entry.record.signal_id for p in pairs)
    assert [p.state for p in pairs] == ["valid", "valid"]                        # one engine per strategy: no shared lock
    c = pair_input("mintY", strategy="breakout_24h", slot=slot_at(0) + 1, signal=closed("0.1", exit_at=at_hours(3)))
    assert [p.state for p in classify_pairs([c, b, a], end_at=END)] == ["valid", "valid", "locked"]   # c is inside a's lock


def test_the_lock_is_per_strategy_like_the_operator_runs_one_engine_per_strategy():
    breakout = pair_input("mintY", strategy="breakout_24h", slot=slot_at(0),
                          signal=closed("0.1", entry_at=at_hours(0.1), exit_at=at_hours(3)))
    dip = pair_input("mintY", strategy="dip_reversion", slot=slot_at(1),
                     signal=closed("0.1", entry_at=at_hours(1.1), exit_at=at_hours(4)))
    breakout_again = pair_input("mintY", strategy="breakout_24h", slot=slot_at(10),
                                signal=closed("0.1", entry_at=at_hours(10.1), exit_at=at_hours(11)))
    dip_again = pair_input("mintY", strategy="dip_reversion", slot=slot_at(20),
                           signal=closed("0.1", entry_at=at_hours(20.1), exit_at=at_hours(21)))
    result = states([dip_again, breakout_again, dip, breakout])
    assert [result[p.entry.record.signal_id] for p in (breakout, dip, breakout_again, dip_again)] == [
        "valid", "valid", "locked", "locked"]                                    # each strategy locks only itself


# ------------------------------------------------------------------------------------- state order, shadows, censoring

def test_the_other_states_follow_the_documented_order():
    censored = pair_input("mintA", slot=slot_at(1), signal=closed("0.1", entry_at=END - timedelta(hours=47)))
    edge_ok = pair_input("mintB", slot=slot_at(1), signal=closed("0.1", entry_at=END - timedelta(hours=48)))
    few = pair_input("mintC", slot=slot_at(1), shadow_rets=[rejected()] * 11 + ["0.02"] * 9)
    enough = pair_input("mintD", slot=slot_at(1), shadow_rets=[rejected()] * 10 + ["0.02"] * 10)
    no_entry = pair_input("mintE", slot=slot_at(1), signal=rejected("slippage"))
    pairs = {p.entry.record.mint: p for p in classify_pairs([censored, edge_ok, few, enough, no_entry], end_at=END)}
    assert {m: p.state for m, p in pairs.items()} == {
        "mintA": "censored", "mintB": "valid", "mintC": "too_few_shadows", "mintD": "valid", "mintE": "signal_no_entry"}
    assert pairs["mintE"].exclusion_reason == "slippage" and pairs["mintA"].exclusion_reason == "censored"
    assert pairs["mintC"].n_valid_shadows == 9 and pairs["mintD"].n_valid_shadows == 10
    assert pairs["mintB"].exclusion_reason is None


def test_a_censored_shadow_is_not_valid_and_is_flagged():
    late = closed("0.02", entry_at=END - timedelta(hours=1))
    pair = classify_pairs([pair_input("mintA", slot=slot_at(1), shadow_rets=[late] * 12 + ["0.02"] * 8)], end_at=END)[0]
    assert pair.n_valid_shadows == 8 and pair.state == "too_few_shadows"
    assert [s.censored for s in pair.shadows] == [True] * 12 + [False] * 8
    assert not any(s.valid for s in pair.shadows[:12]) and all(s.valid for s in pair.shadows[12:])


def test_a_dropped_shadow_is_not_valid_either():
    (pair,) = classify_pairs([pair_input("mintA", slot=slot_at(1))], end_at=END)
    kept, dropped = pair.shadows[0], replace(pair.shadows[1], dropped=True)
    assert kept.valid and not dropped.valid and dropped.result.ret is not None


def test_a_signal_of_a_thin_universe_has_no_shadows_to_count():
    pair = classify_pairs([pair_input("mintA", slot=slot_at(1), status="thin_universe", shadows=0)], end_at=END)[0]
    assert (pair.state, pair.n_valid_shadows, pair.exclusion_reason) == ("thin_universe", 0, "thin_universe")


def test_state_counts_include_every_state_even_at_zero():
    pairs = classify_pairs([pair_input("mintA", slot=slot_at(1))], end_at=END)
    assert state_counts(pairs) == {"valid": 1, "locked": 0, "thin_universe": 0, "signal_no_entry": 0,
                                   "too_few_shadows": 0, "censored": 0}


# ----------------------------------------------------------------------------------------- exclusion rates and bias

def build(n_signals, signal_rejects, shadow_rejects_each, mint_prefix="m"):
    inputs = []
    for i in range(n_signals):
        signal = rejected() if i < signal_rejects else closed("0.1")
        rets = [rejected()] * shadow_rejects_each + ["0.02"] * (20 - shadow_rejects_each)
        inputs.append(pair_input(f"{mint_prefix}{i}", slot=slot_at(i), signal=signal, shadow_rets=rets))
    return classify_pairs(inputs, end_at=END, min_shadows=0)


def test_the_bias_rule_triggers_above_ten_points_and_not_at_exactly_ten():
    ten = exclusion_stats(build(10, 3, 4))                                       # signals 30 %, shadows 20 %
    assert (ten.signal_rate, ten.shadow_rate, ten.gap, ten.biased) == (D("0.3"), D("0.2"), D("0.1"), False)
    over = exclusion_stats(build(10, 4, 4))                                      # 40 % against 20 %
    assert (over.gap, over.biased) == (D("0.2"), True)
    assert (over.signal_rejected, over.signal_entered, over.shadow_rejected, over.shadow_entered) == (4, 6, 40, 160)
    reverse = exclusion_stats(build(10, 0, 8))                                   # shadows rejected far more than signals
    assert reverse.biased and reverse.gap == D("0.4")


def test_censored_and_locked_and_thin_signals_stay_out_of_the_rates():
    base = build(10, 3, 4)
    censored = pair_input("mintC", slot=slot_at(50), signal=closed("0.1", entry_at=END - timedelta(hours=1)))
    thin = pair_input("mintT", slot=slot_at(51), status="thin_universe", shadows=0)
    extended = classify_pairs(
        [pair_input(f"m{i}", slot=slot_at(i), signal=rejected() if i < 3 else closed("0.1"),
                    shadow_rets=[rejected()] * 4 + ["0.02"] * 16) for i in range(10)] + [censored, thin],
        end_at=END, min_shadows=0)
    assert exclusion_stats(extended) == exclusion_stats(base)


def test_a_censored_shadow_is_counted_aside_and_not_as_a_rejection():
    late = closed("0.02", entry_at=END - timedelta(hours=1))
    pairs = classify_pairs([pair_input("mintA", slot=slot_at(1), shadow_rets=[late] * 5 + [rejected()] * 5 + ["0.02"] * 10)],
                           end_at=END, min_shadows=0)
    found = exclusion_stats(pairs)
    assert (found.shadow_censored, found.shadow_rejected, found.shadow_entered) == (5, 5, 10)
    assert found.shadow_rate == stats.CTX.divide(D(5), D(15))                       # 5 rejected of 15 that could be judged


def test_no_data_means_no_rate_and_no_bias():
    found = exclusion_stats([])
    assert (found.signal_rate, found.shadow_rate, found.gap, found.biased) == (None, None, None, False)


# ----------------------------------------------------------------------------------------------- per-signal difference

def valid_pairs(inputs):
    return classify_pairs(inputs, end_at=END)


def test_the_difference_is_the_signal_minus_the_mean_of_its_valid_shadows():
    shadow_rets = ["0.04", "0.00"] * 5 + [rejected()] * 10                       # 10 valid, mean 0.02
    (pair,) = valid_pairs([pair_input("mintY", slot=slot_at(1), signal=closed("0.10"), shadow_rets=shadow_rets)])
    (diff,) = build_pair_diffs([pair], rug_rate=D("0.02"))
    assert isinstance(diff, PairDiff)
    assert (diff.ret_signal, diff.ret_shadow_mean, diff.diff, diff.n_valid_shadows) == (D("0.10"), D("0.02"), D("0.08"), 10)
    assert (diff.signal_id, diff.strategy, diff.mint, diff.day) == (
        pair.entry.record.signal_id, "breakout_24h", "mintY", slot_start(slot_at(1)).date())
    assert dict(diff.components) == {"fee": D("0.0001"), "red": D("0.0004"), "impact": D("0.0002")}


def test_only_valid_pairs_with_enough_shadows_make_a_difference():
    good = pair_input("mintA", slot=slot_at(1))
    few = pair_input("mintB", slot=slot_at(2), shadow_rets=["0.02"] * 12 + [rejected()] * 8)
    pairs = valid_pairs([good, few])
    assert len(build_pair_diffs(pairs, rug_rate=D("0.02"))) == 2
    assert len(build_pair_diffs(pairs, rug_rate=D("0.02"), min_shadows=13)) == 1       # 12 valid shadows < 13
    excluded = classify_pairs([pair_input("mintC", slot=slot_at(1), signal=rejected())], end_at=END)
    assert build_pair_diffs(excluded, rug_rate=D("0.02")) == []


def test_the_rug_is_composed_per_arm_with_nested_rates():
    item = pair_input("mintY", slot=slot_at(1), signal=closed("0.10"), shadow_rets=["0.02"] * 20,
                      signal_rugged=(D("0.02"), D("0.05")))                          # the signal rugs at 2 % and 5 %
    first = replace(item.shadows[0], rugged_at={r: r >= D("0.02") for r in RUG_RATES})   # shadow 0 too
    pairs = valid_pairs([replace(item, shadows=(first, *item.shadows[1:]))])
    low, mid, high = (build_pair_diffs(pairs, rug_rate=rate)[0] for rate in RUG_RATES)
    loss = D("-1.0596")
    assert low.ret_signal == D("0.10") and low.ret_shadow_mean == D("0.02")
    assert mid.ret_signal == loss and mid.ret_shadow_mean == (loss + D("0.02") * 19) / 20
    assert high.ret_signal == loss and mid.diff == high.diff


def test_the_cost_multiplier_scales_the_costs_of_both_arms_and_never_the_rug():
    (pair,) = valid_pairs([pair_input("mintY", slot=slot_at(1), signal=closed("0.10"), shadow_rets=["0.02"] * 20)])
    base = build_pair_diffs([pair], rug_rate=D("0.02"))[0]
    half_more = build_pair_diffs([pair], rug_rate=D("0.02"), cost_multiplier=D("1.5"))[0]
    extra = D("0.5") * (D("0.0001") + D("0.0004") + D("0.0002")) / D("0.025")      # 0.5 x (fee + red + impact) / size
    assert half_more.ret_signal == base.ret_signal - extra
    assert half_more.ret_shadow_mean == base.ret_shadow_mean - extra
    assert dict(half_more.components) == dict(base.components)                       # the components stay the base costs


def test_a_rate_that_was_never_drawn_is_a_clear_error():
    (pair,) = valid_pairs([pair_input("mintY", slot=slot_at(1))])
    with pytest.raises(ValueError, match="rug rate"):
        build_pair_diffs([pair], rug_rate=D("0.07"))


def test_signal_pairs_keep_what_the_report_needs():
    (pair,) = valid_pairs([pair_input("mintY", slot=slot_at(1))])
    assert isinstance(pair, SignalPair) and len(pair.shadows) == 20 and pair.entry.record.mint == "mintY"
