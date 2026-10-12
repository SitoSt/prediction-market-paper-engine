"""Discard rules and verdict of the council (section 6): one known answer per rule, at the boundary."""

from decimal import Decimal

from edge_pair_helpers import pair_diff

from prediction_engine.memecoin.edge import discard
from prediction_engine.memecoin.edge.discard import (
    assess_strategy,
    best_five_discard,
    bias_discard,
    concentration_discard,
    cost_discard,
    day_stats,
    halves_discard,
    ic_discard,
    overall_verdict,
    rug_discard,
    sample_discard,
    t_interval_by_days,
    t_quantile,
    verdict_for,
)
from prediction_engine.memecoin.edge.stats import CTX, ExclusionStats

D = Decimal


def many(n, **kwargs):
    """`n` entries on 30 different days and `n` different tokens."""
    return [pair_diff(i, day=i % 30, **kwargs) for i in range(n)]


def detail(found):
    return dict(found.detail)


def test_the_constants_are_the_preregistered_ones():
    assert (discard.MIN_ENTRIES, discard.MIN_SPAN_DAYS, discard.MIN_DAYS_WITH_ENTRIES, discard.MIN_TOKENS) == (500, 28, 25, 30)
    assert (discard.MAX_TOKEN_SHARE, discard.CONCENTRATION_LIMIT, discard.BEST_FRACTION) == (D("0.10"), D("0.25"), D("0.05"))
    assert (discard.DECISIVE_RATE, discard.STRESS_RATE, discard.INFORMATIVE_RATE, discard.COST_MULTIPLIER) == (
        D("0.02"), D("0.05"), D("0.005"), D("1.5"))


# ------------------------------------------------------------------------------------------------------------ IC

def test_the_ic_discard_triggers_when_the_lower_limit_is_not_above_zero():
    assert not ic_discard((D("0.02"), D("0.001"), D("0.04"))).triggered
    assert ic_discard((D("0.02"), D("0"), D("0.04"))).triggered                  # exactly zero: the interval includes it
    assert ic_discard((D("-0.02"), D("-0.05"), D("-0.01"))).triggered            # wholly negative cannot be a go either
    found = ic_discard((D("0.02"), D("-0.01"), D("0.05")))
    assert found.name == "ic" and detail(found) == {"estimate": "0.02", "lower": "-0.01", "upper": "0.05"}


# ---------------------------------------------------------------------------------------------------------- cost

def test_the_cost_discard_looks_at_the_mean_net_return_of_the_signal_under_the_x15_costs():
    assert not cost_discard(many(10, ret="0.01", diff="0.01")).triggered
    assert cost_discard(many(10, ret="0.00", diff="0.01")).triggered              # zero is not above zero
    flat = [pair_diff(0, ret="0.30"), pair_diff(1, ret="-0.10"), pair_diff(2, ret="-0.10"), pair_diff(3, ret="-0.10")]
    assert cost_discard(flat).triggered
    assert detail(cost_discard(flat[:3] + [pair_diff(3, ret="0")])) == {"mean": "0.025", "n": "4"}
    assert cost_discard([]).triggered                                              # no entries: nothing above zero


# ---------------------------------------------------------------------------------------------------- best 5 %

def test_removing_the_best_five_percent_can_turn_the_mean_to_zero_or_below():
    items = [pair_diff(i, ret="-0.01") for i in range(95)] + [pair_diff(100 + i, ret="1.00") for i in range(5)]
    assert sum(d.ret_signal for d in items) > 0                                    # the mean IS positive
    found = best_five_discard(items)
    assert found.triggered and detail(found)["removed"] == "5" and detail(found)["mean"] == "-0.01"
    assert not best_five_discard([pair_diff(i, ret="0.02") for i in range(100)]).triggered


def test_the_number_of_removed_entries_is_rounded_up():
    for n, removed in ((10, 1), (20, 1), (21, 2), (100, 5), (101, 6)):
        found = best_five_discard([pair_diff(i, ret="0.01") for i in range(n)])
        assert detail(found)["removed"] == str(removed), n
    assert best_five_discard([]).triggered and best_five_discard([pair_diff(0, ret="1")]).triggered   # nothing is left


def test_the_best_are_removed_by_return_and_ties_go_by_signal_id():
    items = [pair_diff(i, ret="0.50" if i < 2 else "-0.01") for i in range(20)]
    found = best_five_discard(items)                                               # one of the two 0.50 stays
    assert detail(found)["removed"] == "1" and detail(found)["n"] == "19"
    assert not found.triggered and detail(found)["mean"] == str(CTX.divide(D("0.50") + D("-0.01") * 18, D(19)))


# ---------------------------------------------------------------------------------------------- concentration

def test_concentration_over_a_quarter_of_the_positive_differences_by_token_or_by_day():
    even = [pair_diff(i, day=i, mint=f"m{i}", diff="0.01") for i in range(8)]       # 12.5 % each
    assert not concentration_discard(even).triggered
    by_token = [pair_diff(i, day=i, mint="same" if i < 2 else f"m{i}", diff="0.01") for i in range(5)]
    found = concentration_discard(by_token)
    assert found.triggered and detail(found)["max_token_share"] == "0.4" and detail(found)["max_day_share"] == "0.2"
    by_day = [pair_diff(i, day=0 if i < 2 else i, mint=f"m{i}", diff="0.01") for i in range(5)]
    found = concentration_discard(by_day)
    assert found.triggered and detail(found)["max_day_share"] == "0.4" and detail(found)["max_token_share"] == "0.2"


def test_exactly_a_quarter_is_allowed_and_negative_differences_are_ignored():
    items = [pair_diff(i, day=i, mint=f"m{i}", diff="0.04") for i in range(4)] + [
        pair_diff(4, day=9, mint="m0", diff="-0.50")]
    found = concentration_discard(items)
    assert not found.triggered and detail(found)["max_token_share"] == "0.25" == detail(found)["max_day_share"]


def test_without_positive_differences_there_is_nothing_to_concentrate():
    found = concentration_discard([pair_diff(0, diff="-0.01"), pair_diff(1, diff="0")])
    assert not found.triggered and detail(found) == {"max_token_share": "0", "max_day_share": "0"}


# ------------------------------------------------------------------------------------------------------------ rug

def test_the_rug_discard_needs_a_positive_mean_at_two_and_at_five_percent():
    good = many(10, ret="0.02")
    bad = many(10, ret="-0.02")
    assert not rug_discard(good, good).triggered
    assert rug_discard(good, bad).triggered and rug_discard(bad, good).triggered
    assert detail(rug_discard(good, bad)) == {"mean_at_2pct": "0.02", "mean_at_5pct": "-0.02"}
    assert rug_discard(many(10, ret="0"), good).triggered


# -------------------------------------------------------------------------------------------------------- halves

def test_halves_split_by_the_median_slot_with_the_same_number_of_entries():
    first_good = [pair_diff(i, slot=100 + i, diff="0.02") for i in range(3)]
    second_bad = [pair_diff(3 + i, slot=200 + i, diff="-0.01") for i in range(3)]
    found = halves_discard(second_bad + first_good)                                  # input order does not matter
    assert found.triggered and detail(found) == {"first": "0.02", "second": "-0.01", "per_half": "3"}
    both = [pair_diff(i, slot=100 + i, diff="0.01") for i in range(6)]
    assert not halves_discard(both).triggered


def test_with_an_odd_count_the_middle_entry_is_left_out_so_the_halves_are_equal():
    items = [pair_diff(i, slot=100 + i, diff=d) for i, d in enumerate(["0.01", "0.01", "-9", "0.01", "0.01"])]
    found = halves_discard(items)                                                    # the -9 is the median entry
    assert not found.triggered and detail(found) == {"first": "0.01", "second": "0.01", "per_half": "2"}


def test_a_zero_estimate_in_one_half_or_too_few_entries_triggers():
    zero = [pair_diff(i, slot=100 + i, diff="0.01" if i < 2 else "0") for i in range(4)]
    assert halves_discard(zero).triggered
    assert halves_discard([pair_diff(0)]).triggered and halves_discard([]).triggered


def test_the_slot_comes_from_the_content_derived_signal_id_and_ties_break_by_id():
    items = [pair_diff(i, slot=7, mint=f"m{i}", diff="0.01" if i < 2 else "-0.01") for i in range(4)]   # same slot for all
    assert halves_discard(items).triggered                                              # m0, m1 first (by id), then m2, m3


# ------------------------------------------------------------------------------------------------------ sample

def enough(n=500, days=30, tokens=50):
    return [pair_diff(i, day=i % days, mint=f"m{i % tokens}") for i in range(n)]


def test_the_sample_rule_needs_every_criterion():
    assert not sample_discard(enough()).triggered
    for kwargs, failing in (({"n": 499}, "entries"), ({"days": 24}, "days_with_entries"), ({"tokens": 29}, "tokens")):
        found = sample_discard(enough(**kwargs))
        assert found.triggered and detail(found)[f"{failing}_ok"] == "false", failing


def test_the_span_of_four_weeks_counts_from_the_first_to_the_last_day_inclusive():
    just = [pair_diff(i, day=0 if i < 250 else 27, mint=f"m{i % 50}") for i in range(500)]      # 28 days inclusive, 2 with entries
    found = sample_discard(just)
    assert detail(found)["span_days"] == "28" and detail(found)["span_ok"] == "true"
    assert detail(found)["days_with_entries"] == "2" and found.triggered                            # but few days with entries
    short = sample_discard([pair_diff(i, day=i % 27, mint=f"m{i % 50}") for i in range(500)])
    assert detail(short)["span_days"] == "27" and detail(short)["span_ok"] == "false"


def test_one_token_over_ten_percent_fails_the_sample_even_with_enough_data():
    items = [pair_diff(i, day=i % 30, mint="whale" if i < 51 else f"m{i % 50}") for i in range(500)]
    found = sample_discard(items)
    assert found.triggered and detail(found)["max_token_share_ok"] == "false" and detail(found)["entries_ok"] == "true"
    ok = [pair_diff(i, day=i % 30, mint="whale" if i < 50 else f"m{i % 50}") for i in range(500)]       # exactly 10 %
    assert not sample_discard(ok).triggered


# -------------------------------------------------------------------------------------------------------- bias

def stats_of(biased, gap="0.2"):
    return ExclusionStats(1, 1, 1, 1, 0, D("0.5"), D("0.3"), D(gap), biased)


def test_the_bias_discard_mirrors_the_exclusion_stats():
    assert bias_discard(stats_of(True)).triggered and not bias_discard(stats_of(False, "0.1")).triggered
    assert detail(bias_discard(stats_of(True))) == {"signal_rate": "0.5", "shadow_rate": "0.3", "gap": "0.2"}


# --------------------------------------------------------------------------------- days and the t control interval

def test_the_effective_days_and_the_biggest_day_share_of_entries():
    items = [pair_diff(i, day=0 if i < 6 else i) for i in range(10)]
    assert day_stats(items) == (5, D("0.6"))
    assert day_stats([]) == (0, D(0))


def test_the_t_quantile_matches_the_tables():
    assert abs(t_quantile(D("0.975"), 30) - D("2.0423")) < D("0.001")
    assert abs(t_quantile(D("0.975"), 10) - D("2.2281")) < D("0.01")
    assert abs(t_quantile(D("0.9875"), 27) - D("2.3685")) < D("0.01")
    assert t_quantile(D("0.5"), 12) == 0


def test_the_t_interval_by_days_is_a_ratio_estimate_with_a_t_margin():
    items = [pair_diff(i, day=i % 10, diff=str(D("0.05") + D(i % 10) / 100)) for i in range(50)]
    estimate, low, high = t_interval_by_days(items)
    assert low < estimate < high and abs((estimate - low) - (high - estimate)) < D("1e-9")
    flat = t_interval_by_days([pair_diff(i, day=i % 5, diff="0.03") for i in range(50)])
    assert flat == (D("0.03"), D("0.03"), D("0.03"))                                # no spread between days: no margin
    assert t_interval_by_days([pair_diff(0)]) is None and t_interval_by_days([pair_diff(i, day=0) for i in range(3)]) is None


# --------------------------------------------------------------------------------------- the strategy assessment

CLEAN = ExclusionStats(0, 10, 0, 200, 0, D(0), D(0), D(0), False)


def assess(base, *, stress=None, costly=None, exclusion=CLEAN):
    return assess_strategy("breakout_24h", base=base, stress=stress if stress is not None else base,
                           costly=costly if costly is not None else base, exclusion=exclusion, seed=7, bootstrap=200)


def test_a_clean_strategy_has_no_discard_and_a_go_when_the_mde_allows_it():
    base = [pair_diff(i, day=i % 30, mint=f"m{i}", diff=str(D("0.04") + D(i % 3) / 100), ret=str(D("0.06") + D(i % 3) / 100))
            for i in range(600)]
    found = assess(base)
    assert [d.triggered for d in found.discards] == [False] * 8
    assert [d.name for d in found.discards] == ["ic", "cost", "best_5pct", "concentration", "rug", "halves", "sample", "bias"]
    assert found.n_entries == 600 and found.n_days == 30 and found.ci[1] > 0 and found.t_interval is not None
    assert verdict_for(found, D("0.01")) == "go" and verdict_for(found, None) == "inconclusive"


def test_the_verdict_order_is_insufficient_then_inconclusive_then_no_go_then_go():
    base = [pair_diff(i, day=i % 30, mint=f"m{i}", diff="0.05", ret="0.06") for i in range(600)]
    assert verdict_for(assess(base), D("0.03")) == "go"                              # an MDE of exactly 3 points is allowed
    assert verdict_for(assess(base), D("0.0300001")) == "inconclusive"
    losing = [pair_diff(i, day=i % 30, mint=f"m{i}", diff="0.05", ret="-0.06") for i in range(600)]
    found = assess(losing)
    assert verdict_for(found, D("0.01")) == "no_go" and [d.name for d in found.discards if d.triggered] == [
        "cost", "best_5pct", "rug"]
    thin = assess(losing[:100])
    assert thin.insufficient and verdict_for(thin, D("0.5")) == "insufficient"       # too little data wins over everything
    assert verdict_for(assess([]), None) == "insufficient" and assess([]).ci is None


def test_a_missing_mde_is_inconclusive_unless_the_data_is_insufficient():
    base = [pair_diff(i, day=i % 30, mint=f"m{i}", diff="0.05", ret="0.06") for i in range(600)]
    assert verdict_for(assess(base), None) == "inconclusive"                         # never a go without an MDE
    assert verdict_for(assess(base[:100]), None) == "insufficient"                   # too little data still wins


def test_a_token_over_ten_percent_is_a_no_go_once_the_amount_of_data_is_there():
    whale = [pair_diff(i, day=i % 30, mint="whale" if i < 80 else f"m{i}", diff="0.05", ret="0.06") for i in range(600)]
    found = assess(whale)
    assert not found.insufficient and verdict_for(found, D("0.01")) == "no_go"
    assert "sample" in [d.name for d in found.discards if d.triggered]


def test_the_bias_is_a_discard_and_the_sensitivity_inputs_are_independent():
    base = [pair_diff(i, day=i % 30, mint=f"m{i}", diff="0.05", ret="0.06") for i in range(600)]
    biased = assess(base, exclusion=stats_of(True))
    assert "bias" in [d.name for d in biased.discards if d.triggered] and verdict_for(biased, D("0.01")) == "no_go"
    bad_stress = assess(base, stress=[pair_diff(i, day=i % 30, mint=f"m{i}", diff="0.05", ret="-0.06") for i in range(600)])
    assert [d.name for d in bad_stress.discards if d.triggered] == ["rug"]
    bad_cost = assess(base, costly=[pair_diff(i, day=i % 30, mint=f"m{i}", diff="0.05", ret="-0.01") for i in range(600)])
    assert [d.name for d in bad_cost.discards if d.triggered] == ["cost"]


# ------------------------------------------------------------------------------------------------- overall verdict

def test_one_strategy_passing_is_a_go_only_for_it():
    assert overall_verdict({"breakout_24h": "go", "dip_reversion": "no_go"}) == ("go", ("breakout_24h",))
    assert overall_verdict({"breakout_24h": "insufficient", "dip_reversion": "no_go"}) == ("insufficient", ())
    assert overall_verdict({"breakout_24h": "inconclusive", "dip_reversion": "no_go"}) == ("inconclusive", ())
    assert overall_verdict({"breakout_24h": "no_go", "dip_reversion": "no_go"}) == ("no_go", ())
    assert overall_verdict({}) == ("insufficient", ())
