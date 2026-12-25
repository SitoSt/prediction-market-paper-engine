"""Go/no-go rules and verdict of the v2 preregistration (sections 8, 11, 12): known answers, at the boundary."""

import math
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from edge_pair_helpers import pair_diff

from prediction_engine.memecoin.edge import discard
from prediction_engine.memecoin.edge.discard import (
    RULE_NAMES,
    assess_strategy,
    break_even_rate,
    cost_rule,
    day_stats,
    edge_rule,
    halves_rule,
    is_sufficient,
    mean_without_best,
    net_return,
    net_rule,
    overall_verdict,
    positive_shares,
    sample_checks,
    t_interval_by_days,
    t_quantile,
    top_token_rule,
    unseen_loss_rule,
    verdict_for,
)
from prediction_engine.memecoin.edge.stats import ExclusionStats

D = Decimal
SPAN = timedelta(weeks=8)
CLEAN = ExclusionStats(0, 10, 0, 200, 0, D(0), D(0), D(0), False)
BIASED = ExclusionStats(1, 1, 1, 1, 0, D("0.5"), D("0.3"), D("0.2"), True)


def detail(found):
    return dict(found.detail)


def good(n=600, *, days=45, ret="0.06", diff="0.05"):
    """Entries on `days` days and `n` tokens, with a little spread between days."""
    return [pair_diff(i, day=i % days, mint=f"m{i}", ret=str(D(ret) + D(i % days % 3) / 1000),
                      diff=str(D(diff) + D(i % days % 3) / 1000)) for i in range(n)]


def test_the_constants_are_the_preregistered_ones():
    assert (discard.MIN_ENTRIES, discard.MIN_WEEKS, discard.MAX_WEEKS, discard.MIN_DAYS_WITH_ENTRIES, discard.MIN_TOKENS) == (
        500, 8, 26, 40, 30)
    assert (discard.MAX_TOKEN_SHARE, discard.MAX_UNSEEN_SHARE, discard.FRAGILE_RATE) == (D("0.10"), D("0.05"), D("0.05"))
    assert (discard.DECISIVE_RATE, discard.COST_MULTIPLIER, discard.T_LEVEL) == (D("0.02"), D("1.5"), D("0.9875"))
    assert discard.INFORMATIVE_RATES == (D("0.005"), D("0.01"), D("0.05"))


# ---------------------------------------------------------------------------------------------- the t limit by days

def test_the_t_quantile_matches_the_tables():
    assert abs(t_quantile(D("0.975"), 30) - D("2.0423")) < D("0.001")
    assert abs(t_quantile(D("0.9875"), 39) - D("2.3313")) < D("0.002")
    assert t_quantile(D("0.5"), 12) == 0


def test_the_t_interval_is_the_ratio_estimate_with_the_error_between_days():
    items = [pair_diff(i, day=2 * (i % 10), diff=str(D(i % 10) / 100)) for i in range(50)]    # no neighbouring days
    estimate, low, high = t_interval_by_days(items)
    error = math.sqrt(sum((d / 100 - 0.045) ** 2 for d in range(10)) / 9 / 10)            # classic error of ten equal blocks
    assert estimate == D("0.045") and abs(float(estimate - low) - float(t_quantile(D("0.9875"), 9)) * error) < 1e-9
    assert high - estimate == estimate - low
    assert t_interval_by_days([pair_diff(0)]) is None and t_interval_by_days([pair_diff(i, day=0) for i in range(3)]) is None


def test_repeating_entries_inside_a_day_does_not_shrink_the_error():
    few = [pair_diff(i, day=i, diff=str(D(i % 2) / 10)) for i in range(20)]
    many = [pair_diff(1000 * k + i, day=i, diff=str(D(i % 2) / 10)) for i in range(20) for k in range(10)]
    assert abs(t_interval_by_days(few)[1] - t_interval_by_days(many)[1]) < D("1e-40")


# -------------------------------------------------------------------------------------------------------- the rules

def test_edge_looks_at_the_difference_and_net_at_the_signal_return():
    beats_but_loses = good(ret="-0.02", diff="0.05")
    assert edge_rule(beats_but_loses).passed and not net_rule(beats_but_loses).passed
    wins_with_the_market = good(ret="0.06", diff="-0.01")
    assert not edge_rule(wins_with_the_market).passed and net_rule(wins_with_the_market).passed


def test_a_positive_mean_with_a_limit_at_or_below_zero_does_not_pass():
    noisy = [pair_diff(i, day=i, ret="0.5" if i % 2 else "-0.4") for i in range(20)]
    assert t_interval_by_days(noisy, net_return)[0] > 0 and not net_rule(noisy).passed
    flat = [pair_diff(i, day=i, ret="0", diff="0") for i in range(20)]
    assert not net_rule(flat).passed and not edge_rule(flat).passed                       # exactly zero is not above zero
    assert not net_rule([]).passed and not edge_rule([pair_diff(0)]).passed


def test_halves_use_the_net_return_split_by_the_median_slot():
    first = [pair_diff(i, slot=100 + i, ret="0.05") for i in range(3)]
    second = [pair_diff(3 + i, slot=200 + i, ret="-0.01", diff="0.09") for i in range(3)]
    found = halves_rule(second + first)                                                      # input order does not matter
    assert not found.passed and detail(found) == {"first": "0.05", "second": "-0.01", "per_half": "3"}
    odd = [pair_diff(i, slot=100 + i, ret=r) for i, r in enumerate(["0.01", "0.01", "-9", "0.01", "0.01"])]
    assert halves_rule(odd).passed and detail(halves_rule(odd))["per_half"] == "2"           # the median entry stays out
    assert not halves_rule([pair_diff(0)]).passed and not halves_rule([]).passed


def test_the_result_must_survive_without_the_token_that_contributes_most():
    carried = [pair_diff(i, mint="star", ret="0.50") for i in range(5)] + [pair_diff(9 + i, ret="-0.01") for i in range(95)]
    assert sum(d.ret_signal for d in carried) > 0
    found = top_token_rule(carried)
    assert not found.passed and detail(found) == {"token": "star", "removed": "5", "mean": "-0.01"}
    by_sum = [pair_diff(0, mint="once", ret="0.30")] + [pair_diff(1 + i, mint="often", ret="0.10") for i in range(5)]
    assert detail(top_token_rule(by_sum))["token"] == "often"                                 # the sum counts, not one entry
    tie = [pair_diff(0, mint="b", ret="0.1"), pair_diff(1, mint="a", ret="0.1")]
    assert detail(top_token_rule(tie))["token"] == "a"
    assert not top_token_rule([pair_diff(0)]).passed and not top_token_rule([]).passed       # nothing is left


def test_cost_and_unseen_loss_need_a_mean_above_zero():
    for rule, name in ((cost_rule, "cost"), (unseen_loss_rule, "unseen_loss")):
        assert rule(good()).passed and rule(good()).name == name
        assert not rule([pair_diff(0, ret="0")]).passed and not rule([]).passed


# ------------------------------------------------------------------------------------------------ sample and numbers

def test_the_sample_needs_every_criterion():
    assert is_sufficient(sample_checks(good(500, days=40), SPAN))
    cases = (("entries", good(499, days=40), SPAN), ("days_with_entries", good(500, days=39), SPAN),
             ("span_days", good(500, days=40), SPAN - timedelta(seconds=1)),
             ("tokens", [replace(d, mint=f"m{i % 29}") for i, d in enumerate(good(500))], SPAN),
             ("max_token_share", [replace(d, mint="whale") if i < 51 else d for i, d in enumerate(good(500))], SPAN))
    for name, base, span in cases:
        assert [key for key, (_, ok) in sample_checks(base, span).items() if not ok] == [name]
    exactly = [replace(d, mint="whale") if i < 50 else d for i, d in enumerate(good(500))]
    assert is_sufficient(sample_checks(exactly, SPAN))                                        # exactly 10 % is allowed
    assert not is_sufficient(sample_checks([], SPAN))


def test_the_break_even_risk_is_where_the_mean_becomes_zero():
    loss = D("-1.05")
    rate = break_even_rate(D("0.07"), loss)
    assert rate == D("0.0625") and (1 - rate) * D("0.07") + rate * loss == 0
    assert break_even_rate(D("-0.01"), loss) == 0 and break_even_rate(None, loss) is None


def test_the_informative_numbers():
    items = [pair_diff(i, ret="-0.01") for i in range(95)] + [pair_diff(100 + i, ret="1.00") for i in range(5)]
    assert mean_without_best(items) == D("-0.01") and mean_without_best([]) is None
    shares = positive_shares([pair_diff(i, day=i, mint="same" if i < 2 else f"m{i}", diff="0.01") for i in range(5)]
                             + [pair_diff(9, day=9, mint="z", diff="-1")])
    assert shares == {"token": D("0.4"), "day": D("0.2")} and positive_shares([]) == {"token": 0, "day": 0}
    assert day_stats([pair_diff(i, day=0 if i < 6 else i) for i in range(10)]) == (5, D("0.6")) and day_stats([]) == (0, 0)


# ------------------------------------------------------------------------------------------------------- the verdict

def assess(base, **changes):
    fields = {"costly": base, "unseen_lost": base, "break_even": D("0.08"), "unseen_share": D(0), "exclusion": CLEAN,
              "span": SPAN, "seed": 7, "bootstrap": 50}
    fields.update(changes)
    return assess_strategy("breakout_24h", base=base, **fields)


OK_MDE = D("0.01")


def test_a_clean_strategy_passes_every_rule_and_is_a_go():
    found = assess(good())
    assert tuple(r.name for r in found.rules) == RULE_NAMES and all(r.passed for r in found.rules)
    assert found.n_entries == 600 and found.n_days == 45 and found.bootstrap_ci is not None
    assert verdict_for(found, OK_MDE) == "go"


@pytest.mark.parametrize("changes, base, failing", [
    ({}, good(diff="-0.01"), {"edge"}),
    ({"costly": good(ret="-0.01")}, good(), {"cost"}),
    ({"unseen_lost": good(ret="-0.01")}, good(), {"unseen_loss"}),
    ({}, good(ret="-0.02"), {"net", "halves", "top_token", "cost", "unseen_loss"}),
])
def test_any_failed_rule_is_a_no_go(changes, base, failing):
    found = assess(base, **changes)
    assert {r.name for r in found.rules if not r.passed} == failing and verdict_for(found, OK_MDE) == "no_go"


def test_a_go_that_would_not_survive_a_five_percent_risk_is_fragile():
    assert verdict_for(assess(good(), break_even=D("0.0499")), OK_MDE) == "go_fragile"
    assert verdict_for(assess(good(), break_even=D("0.05")), OK_MDE) == "go"


def test_the_order_is_biased_insufficient_inconclusive_no_go():
    losing = good(ret="-0.02")
    assert verdict_for(assess(losing[:100], exclusion=BIASED), None) == "biased"
    assert verdict_for(assess(losing[:100]), None) == "insufficient"
    assert verdict_for(assess(losing), None) == "inconclusive"                                # a missing MDE is never a go
    assert verdict_for(assess(losing), D("0.0300001")) == "inconclusive"
    assert verdict_for(assess(losing, unseen_share=D("0.0501")), OK_MDE) == "inconclusive"
    assert verdict_for(assess(losing), OK_MDE) == "no_go"
    assert verdict_for(assess(good(), unseen_share=D("0.05")), D("0.03")) == "go"             # both limits are inclusive
    assert verdict_for(assess([]), None) == "insufficient" and assess([]).bootstrap_ci is None


def test_the_bootstrap_and_the_concentration_decide_nothing():
    crowded = [replace(d, diff=d.diff + (D(3) if d.day == good(1)[0].day else D(0))) for d in good()]
    assert positive_shares(crowded)["day"] > D("0.25")
    assert "bootstrap" not in RULE_NAMES and len(assess(crowded).rules) == 6


def test_a_go_is_only_for_the_strategies_that_earned_it():
    assert overall_verdict({"a": "go", "b": "no_go"}) == ("go", ("a",))
    assert overall_verdict({"a": "go_fragile", "b": "insufficient"}) == ("go_fragile", ("a",))
    assert overall_verdict({"a": "go_fragile", "b": "go"}) == ("go", ("a", "b"))
    assert overall_verdict({"a": "biased", "b": "no_go"}) == ("biased", ())
    assert overall_verdict({"a": "insufficient", "b": "inconclusive"}) == ("insufficient", ())
    assert overall_verdict({"a": "no_go", "b": "no_go"}) == ("no_go", ()) and overall_verdict({}) == ("insufficient", ())
