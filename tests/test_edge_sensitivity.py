"""Informative sensitivities (they never decide): known answers on hand-made pairs."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from edge_pair_helpers import (
    END,
    at_hours,
    closed,
    pair_diff,
    pair_input,
    record,
    rejected,
)
from slot_helpers import BASE

from prediction_engine.memecoin.edge.coverage import DayCoverage
from prediction_engine.memecoin.edge.sensitivity import (
    coverage_included_summary,
    liquidity_key,
    mean_with_network_fee,
    move_key,
    no_lock_summary,
    not_traded_zero_summary,
    summarize,
    tercile_summaries,
    total_loss_shares,
    unseen_share,
    unseen_views,
    usd_summary,
    without_unseen,
)
from prediction_engine.memecoin.edge.stats import CTX, build_pair_diffs, classify_pairs
from prediction_engine.memecoin.edge.types import LegResult

D = Decimal
RATE = D(0)                                      # the assumed risk has its own tests: here plain returns


def at_slot(hours):
    return BASE + int(hours * 12)


def test_the_summary_is_n_and_three_means():
    found = summarize([pair_diff(0, diff="0.04", ret="0.10"), pair_diff(1, diff="0.02", ret="0.06")])
    assert found == {"n": 2, "mean_signal": D("0.08"), "mean_shadow": D("0.05"), "mean_diff": D("0.03")}
    assert summarize([]) == {"n": 0, "mean_signal": None, "mean_shadow": None, "mean_diff": None}


def test_without_the_lock_the_overlapping_entries_count_again():
    a = pair_input("mintY", slot=at_slot(0), signal=closed("0.1", entry_at=at_hours(0.1), exit_at=at_hours(3)))
    b = pair_input("mintY", slot=at_slot(5), signal=closed("0.1", entry_at=at_hours(5.1), exit_at=at_hours(6)))
    assert [p.state for p in classify_pairs([a, b], end_at=END)] == ["valid", "locked"]
    assert no_lock_summary([a, b], END, RATE)["n"] == 2
    seen = {classify_pairs([a], end_at=END)[0].entry.day: DayCoverage(classify_pairs([a], end_at=END)[0].entry.day, 10, 1, 1)}
    assert no_lock_summary([a, b], END, RATE, coverage=seen)["n"] == 0            # the same coverage rule as the headline


def test_not_traded_counts_as_zero_in_both_arms():
    traded = pair_input("mintA", slot=at_slot(1), signal=closed("0.10"), shadow_rets=["0.02"] * 20)
    no_signal = pair_input("mintB", slot=at_slot(2), signal=rejected(), shadow_rets=["0.04"] * 10 + [rejected()] * 10)
    found = not_traded_zero_summary(classify_pairs([traded, no_signal], end_at=END), RATE)
    assert found == {"n": 2, "mean_signal": D("0.05"), "mean_shadow": D("0.02"), "mean_diff": D("0.03")}


def test_not_traded_leaves_out_the_pairs_that_are_locked_thin_or_censored_and_the_censored_shadows():
    late = closed("0.5", entry_at=END - timedelta(hours=1))        # entered inside the last 48 h
    pairs = classify_pairs([
        pair_input("mintA", slot=at_slot(1), shadow_rets=["0.02"] * 10 + [late] * 10),
        pair_input("mintT", slot=at_slot(2), status="thin_universe", shadows=0),
    ], end_at=END)
    found = not_traded_zero_summary(pairs, RATE)
    assert found["n"] == 1 and found["mean_shadow"] == D("0.02")                   # the late shadows count for nothing


def test_low_coverage_days_can_be_included_again():
    pairs = classify_pairs([pair_input("mintA", slot=at_slot(1)), pair_input("mintB", slot=at_slot(30))], end_at=END)
    assert coverage_included_summary(pairs, RATE)["n"] == 2


def test_terciles_split_the_sorted_signals_in_three_and_keep_the_unknown_apart():
    pairs = classify_pairs(
        [pair_input(f"m{i}", slot=at_slot(i), liquidity=str(1000 * (i + 1))) for i in range(9)], end_at=END, lock=False)
    diffs = build_pair_diffs(pairs, rug_rate=RATE)
    records = {p.entry.record.signal_id: p.entry.record for p in pairs}
    found = tercile_summaries(diffs, records, liquidity_key)
    assert [found[k]["n"] for k in ("low", "mid", "high")] == [3, 3, 3] and "unknown" not in found
    low_ids = {d.signal_id for d in diffs if records[d.signal_id].liquidity_usd <= D(3000)}
    assert {d.signal_id for d in diffs[:3]} == low_ids                              # ids sorted by value fall in "low"
    records[diffs[0].signal_id] = replace(records[diffs[0].signal_id], h24_change_pct=None)
    unknown = tercile_summaries(diffs[:4], records, move_key)
    assert unknown["unknown"]["n"] == 1 and sum(unknown[k]["n"] for k in ("low", "mid", "high")) == 3


def test_the_keys_are_the_liquidity_and_the_absolute_24h_change():
    assert move_key(record(h24="-12.5")) == D("12.5") and move_key(record(h24="5")) == D(5)
    assert liquidity_key(record(liquidity="777")) == D(777)
    assert move_key(record(h24=None)) is None


def test_the_three_unseen_forms_are_total_loss_recovered_value_and_excluded():
    total = closed("-1.0596", flags={"unseen_gap", "unseen_total_loss"})
    recovered = closed("0.04", flags={"unseen_gap", "unseen_surcharge"})
    clean = closed("0.10")
    shadows = [total] * 2 + [recovered] * 3 + [clean] * 15
    pairs = classify_pairs([
        pair_input("mintA", slot=at_slot(1), signal=total, shadow_rets=shadows),
        pair_input("mintB", slot=at_slot(2), signal=recovered, shadow_rets=shadows),
        pair_input("mintC", slot=at_slot(3), signal=clean, shadow_rets=shadows),
    ], end_at=END)
    views = unseen_views(pairs, RATE)
    assert views["total_loss"] == {"signal": {"n": 1, "mean_ret": D("-1.0596")},
                                   "shadow": {"n": 6, "mean_ret": D("-1.0596")}}
    assert views["recovered"]["signal"] == {"n": 1, "mean_ret": D("0.04")} and views["recovered"]["shadow"]["n"] == 9
    assert views["excluded"] == {"n": 1, "mean_signal": D("0.10"), "mean_shadow": D("0.10"), "mean_diff": D("0")}


def test_dropping_the_unseen_keeps_a_pair_only_with_enough_clean_shadows():
    unseen = closed("0.04", flags={"unseen_surcharge"})
    pair = classify_pairs([pair_input("mintA", slot=at_slot(1), shadow_rets=[unseen] * 11 + ["0.02"] * 9)], end_at=END)
    (kept,) = without_unseen(pair, min_shadows=9)
    assert kept.n_valid_shadows == 9 and kept.state == "valid"
    assert without_unseen(pair, min_shadows=10) == []
    assert pair[0].n_valid_shadows == 20                                              # the input is untouched


def leg(side, usd_net, rate):
    return LegResult(side=side, reason="x", slot=BASE, at=at_hours(1), quantity=D(1), usd_net=D(usd_net), sol_usd=D(rate),
                     fee_usd=D(0), fee_sol=D(0), network_sol=D("0.0002"), impact_sol=D(0))


def test_the_usd_version_is_the_proceeds_minus_the_spend_and_the_network_fees_in_dollars():
    result = replace(closed("0.1"), legs=(leg("buy", "3.75", "150"), leg("sell", "4.50", "160")))
    found = usd_summary(classify_pairs([pair_input("mintA", slot=at_slot(1), signal=result)], end_at=END))
    pnl = D("4.50") - D("0.0002") * 160 - D("3.75") - D("0.0002") * 150
    assert found == {"n": 1, "mean_pnl_usd": pnl, "mean_return_usd": CTX.divide(pnl, D("3.75"))}
    assert usd_summary([]) == {"n": 0, "mean_pnl_usd": None, "mean_return_usd": None}


def test_the_usd_version_is_computed_at_fifty_digits_not_at_the_global_context():
    rate = "1.23456789012345678901234567891"                                          # 30 digits: a 28-digit product rounds
    result = replace(closed("0.1"), legs=(leg("buy", "3.75", rate), leg("sell", "4.50", rate)))
    found = usd_summary(classify_pairs([pair_input("mintA", slot=at_slot(1), signal=result)], end_at=END))
    fee = CTX.multiply(D("0.0002"), D(rate))
    pnl = CTX.subtract(CTX.subtract(D("4.50"), fee), CTX.add(D("3.75"), fee))
    assert found["mean_pnl_usd"] == pnl
    assert found["mean_return_usd"] == CTX.divide(pnl, D("3.75"))


def test_the_share_of_unseen_signal_entries():
    unseen = closed("0.04", flags={"unseen_surcharge"})
    pairs = classify_pairs([pair_input(f"m{i}", slot=at_slot(i + 1), signal=unseen if i == 0 else None) for i in range(4)], end_at=END)
    assert unseen_share(pairs) == D("0.25") and unseen_share([]) == 0


def test_a_dearer_network_fee_is_charged_once_per_operation():
    item = pair_diff(0, ret="0.10")                                                 # 0.0004 SOL of network fees: two operations
    found = mean_with_network_fee([item], fee=D("0.001"), base_fee=D("0.0002"), size=D("0.025"), rate=D("0.02"))
    assert found == D("0.10") - D("0.98") * 2 * D("0.0008") / D("0.025")
    assert mean_with_network_fee([], fee=D("0.001"), base_fee=D("0.0002"), size=D("0.025"), rate=D(0)) is None


def test_the_real_total_losses_are_compared_between_the_arms():
    lost = closed("-1.0596", flags={"unseen_total_loss"})
    pairs = classify_pairs([pair_input(f"m{i}", slot=at_slot(i + 1), signal=lost if i == 0 else None,
                                       shadow_rets=[lost] * 2 + ["0.02"] * 18) for i in range(4)], end_at=END)
    assert total_loss_shares(pairs) == {"signal": D("0.25"), "shadow": D("0.1"), "signals_suffer_more": True}
    assert total_loss_shares([]) == {"signal": None, "shadow": None, "signals_suffer_more": False}
