"""The two documents of the evaluation: the blind check (no signal returns) and the report of the single opening."""

import hashlib
import json
import random
from datetime import timedelta
from decimal import Decimal

import pytest
from edge_pair_helpers import (
    bulk_inputs,
    closed,
    evaluation_of,
    pair_input,
    rejected,
    with_risk,
)
from edge_run_helpers import SEED
from memecoin_helpers import NOW
from slot_helpers import BASE

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.edge import report as report_module
from prediction_engine.memecoin.edge.reconcile import Reconciliation
from prediction_engine.memecoin.edge.report import (
    CHECK_FILE,
    LIMITS,
    REPORT_FILE,
    SHADOW_RETURNS_FILE,
    SIGNALS_FILE,
    OpeningRefused,
    begin_opening,
    build_check,
    build_report,
    canonical_json,
    jsonable,
    load_check,
    report_hash_of_file,
    verify_same_evaluation,
    write_check,
    write_outputs,
)
from prediction_engine.memecoin.edge.run import EvalOptions, run_evaluation

D = Decimal
SETTINGS = MemecoinSettings()
SECTIONS = {"schema", "meta", "counts", "coverage", "results", "assessment", "unseen_forms", "fill_delay",
            "sensitivities", "mde", "verdict", "reconciliation", "limits", "report_sha256"}


def report_of(inputs, **kwargs):
    return build_report(evaluation_of(inputs, **kwargs), SETTINGS)


def check_of(inputs, **kwargs):
    return build_check(evaluation_of(inputs, **kwargs), SETTINGS)


def both(n=600, **kwargs):
    return bulk_inputs(n, strategy="breakout_24h", **kwargs) + bulk_inputs(n, strategy="dip_reversion", **kwargs)


# ------------------------------------------------------------------------------------------------- canonical JSON

def test_values_become_plain_json_with_decimals_as_text_and_no_floats_allowed():
    assert jsonable({D("0.005"): D("1E-7"), "b": (1, None, True), "a": frozenset({"z", "a"})}) == {
        "0.005": "0.0000001", "b": [1, None, True], "a": ["a", "z"]}
    with pytest.raises(TypeError, match="float"):
        jsonable({"x": 0.1})
    with pytest.raises(TypeError, match="cannot put"):
        jsonable(object())
    assert canonical_json({"b": 1, "a": D("2.50")}) == '{"a":"2.50","b":1}'


def test_the_report_has_every_section_of_the_spec_and_no_float_anywhere():
    document = report_of(both(40)).document
    assert set(document) == SECTIONS

    def walk(value):
        assert not isinstance(value, float)
        for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
            walk(item)

    walk(document)
    meta = document["meta"]
    assert {"source_sha256", "series_sha256", "signals_sha256", "from", "to", "snapshot_ids", "versions", "settings",
            "options", "code_commit", "check_sha256"} <= set(meta)
    assert meta["code_commit"] == "c" * 40 and meta["options"]["run_id"] == "run"
    assert meta["versions"] == {
        "strategies": {"breakout_24h": "1", "dip_reversion": "1"}, "pass_a": "pass-a-1", "report_schema": "edge-report-2",
        "schema_version": 9,
        "tags": {"shadow": "shadow-v2", "bootstrap": "bootstrap-v2", "null": "random_eligible-v2"}}
    assert meta["settings"]["values"]["entry_size_sol"] == "0.025" and "jupiter_api_key" not in canonical_json(document)
    assert "seed" not in meta["settings"]["values"] and meta["settings"]["values"]["v2_null_seed"] is None  # unset: null
    fixed = build_report(evaluation_of(both(40)), MemecoinSettings(v2_null_seed=20261012)).document
    assert fixed["meta"]["settings"]["values"]["v2_null_seed"] == "20261012"         # the real seed setting
    assert set(document["limits"]) == set(LIMITS) and "entry_delay" in document["limits"]
    assert set(document["counts"]["by_strategy"]["breakout_24h"]) >= {
        "states", "signal_rejections", "shadow_rejections", "censored_signals", "censored_shadows", "exclusion"}
    assert set(document["unseen_forms"]["breakout_24h"]) == {"total_loss", "recovered", "excluded"}
    assert set(document["sensitivities"]["breakout_24h"]) == {
        "costs_x2", "network_fee_0.001", "without_best_5pct", "positive_difference_shares",
        "no_lock", "total_loss_shares", "not_traded_is_zero", "low_coverage_days_included", "liquidity_terciles", "move_24h_terciles",
        "unseen_policy", "usd"}
    assert set(document["sensitivities"]["breakout_24h"]["unseen_policy"]) == {"surcharge_0", "surcharge_30", "total_loss"}
    assert set(document["results"]["dip_reversion"]) == {"0.005", "0.01", "0.02", "0.05"}
    assert set(document["fill_delay"]) == {"signal_seconds", "shadow_seconds"}
    assert document["reconciliation"]["exact"] is True


def test_the_hash_is_the_sha256_of_the_canonical_report_without_it(tmp_path):
    report = report_of(both(40))
    paths = write_outputs(report, tmp_path / "out")
    assert [p.name for p in paths] == [REPORT_FILE, SIGNALS_FILE] and len(list((tmp_path / "out").iterdir())) == 2
    assert report_hash_of_file(paths[0]) == report.report_sha256 == report.document["report_sha256"]
    text = paths[0].read_text()
    assert text.endswith("\n") and json.loads(text) == report.document and text == canonical_json(report.document) + "\n"


def test_the_outputs_are_written_atomically(tmp_path, monkeypatch):
    def refuse(src, dst):
        raise OSError("disk full at the rename")

    monkeypatch.setattr("os.replace", refuse)
    with pytest.raises(OSError, match="rename"):
        write_outputs(report_of(both(40)), tmp_path / "out")
    assert list((tmp_path / "out").iterdir()) == []                                  # no half file, no leftover .tmp


def test_signals_jsonl_has_one_line_per_signal_whatever_its_state(tmp_path):
    inputs = both(40) + [pair_input("mintX", slot=BASE + 7, status="thin_universe", shadows=0),
                         pair_input("mintR", slot=BASE + 8, signal=rejected("slippage"))]
    report = report_of(inputs)
    _, signals = write_outputs(report, tmp_path)
    lines = [json.loads(line) for line in signals.read_text().splitlines()]
    assert len(lines) == 82 == report.document["counts"]["signals"]
    by_id = {line["signal_id"]: line for line in lines}
    assert by_id[f"breakout_24h|mintX|{BASE + 7}"]["state"] == "thin_universe"
    rejected_line = by_id[f"breakout_24h|mintR|{BASE + 8}"]
    assert rejected_line["state"] == "signal_no_entry" and rejected_line["exclusion_reason"] == "slippage"
    assert rejected_line["by_rate"]["0.02"] is None
    valid = next(line for line in lines if line["state"] == "valid")
    assert set(valid["by_rate"]) == {"0.005", "0.01", "0.02", "0.05"} and len(valid["shadows"]) == 20
    assert report.document["meta"]["signals_sha256"] == report.signals_sha256


# ----------------------------------------------------------------------------------------------------- the verdict

BOTH = ("breakout_24h", "dip_reversion")


def test_a_clean_large_sample_is_a_go_computed_by_the_report():
    document = report_of(both()).document                        # 8 % per signal: it survives a 5 % risk
    assert document["verdict"]["overall"] == "go" and document["verdict"]["go_for"] == list(BOTH)
    for strategy in BOTH:
        found = document["assessment"][strategy]
        assert found["verdict"] == "go" and found["n_entries"] == 600 and found["n_days"] == 45
        assert all(rule["passed"] for rule in found["rules"].values()) and len(found["rules"]) == 6
        assert D(found["mean_signal_net"]) == with_risk("0.08")
        assert D(document["mde"][strategy]["value"]) < D("0.03") and document["mde"][strategy]["n_signals"] == 600


def test_a_strategy_that_only_survives_the_assumed_risk_is_a_fragile_go():
    document = report_of(both(signal_ret="0.045")).document      # a total loss is -1.0676 with the default settings
    assert document["verdict"]["overall"] == "go_fragile"
    rate = D(document["assessment"]["breakout_24h"]["break_even_risk"])
    assert abs(rate - D("0.045") / D("1.1126")) < D("1e-20")
    assert D(document["results"]["breakout_24h"]["0.05"]["mean_signal"]) < 0 < D(document["results"]["breakout_24h"]["0.02"]["mean_signal"])


def test_one_losing_strategy_is_a_no_go_and_the_go_is_only_for_the_other():
    inputs = bulk_inputs(600, strategy="breakout_24h") + bulk_inputs(600, strategy="dip_reversion", signal_ret="-0.05")
    document = report_of(inputs).document
    assert document["verdict"]["overall"] == "go" and document["verdict"]["go_for"] == ["breakout_24h"]
    assert document["verdict"]["per_strategy"] == {"breakout_24h": "go", "dip_reversion": "no_go"}
    assert not any(rule["passed"] for rule in document["assessment"]["dip_reversion"]["rules"].values())


def test_the_total_loss_view_of_the_unseen_positions_decides():
    evaluation = evaluation_of(both())
    lost = tuple(pair_input(i.entry.record.mint, strategy=i.entry.record.strategy, slot=i.entry.record.slot,
                            signal=closed("-1.0596", entry_at=i.signal.entry_at) if n % 10 == 0 else i.signal)
                 for n, i in enumerate(evaluation.inputs))
    evaluation.inputs_by_policy["total_loss"] = lost
    document = build_report(evaluation, SETTINGS).document
    rules = document["assessment"]["breakout_24h"]["rules"]
    assert [name for name, rule in rules.items() if not rule["passed"]] == ["unseen_loss"]
    assert document["verdict"]["overall"] == "no_go"


def test_too_many_unseen_signal_entries_are_inconclusive():
    inputs = [i if n % 10 else pair_input(i.entry.record.mint, strategy=i.entry.record.strategy, slot=i.entry.record.slot,
                                          signal=closed("0.08", entry_at=i.signal.entry_at, flags={"unseen_surcharge"}))
              for n, i in enumerate(both())]
    document = report_of(inputs).document
    assert document["assessment"]["breakout_24h"]["unseen_share"] == "0.1"
    assert document["verdict"]["overall"] == "inconclusive"


def test_a_range_without_signals_gives_a_complete_report_and_no_conclusion():
    document = report_of([]).document
    assert set(document) == SECTIONS and document["verdict"]["overall"] == "insufficient"
    assert document["counts"]["signals"] == 0
    assert document["mde"] == {s: {"value": None, "n_signals": 0, "shadow_returns_sha256": hashlib.sha256(b"{}").hexdigest()}
                               for s in BOTH}
    assert document["results"]["breakout_24h"]["0.02"]["n"] == 0 and document["results"]["breakout_24h"]["0.02"]["ci"] is None
    assert document["assessment"]["dip_reversion"]["net_t"] is None
    assert document["fill_delay"]["signal_seconds"] == {"n": 0, "min": None, "median": None, "max": None}


def test_too_little_data_is_insufficient_whatever_else_looks_like():
    document = report_of(both(10)).document
    assert document["verdict"]["overall"] == "insufficient" and document["assessment"]["breakout_24h"]["insufficient"] is True


def test_a_gap_over_ten_points_between_the_exclusion_rates_is_biased_and_never_a_go():
    inputs = bulk_inputs(800, strategy="breakout_24h", rejected_every=7) + bulk_inputs(600, strategy="dip_reversion")
    document = report_of(inputs).document
    found = document["counts"]["by_strategy"]["breakout_24h"]["exclusion"]
    assert D(found["gap"]) == D("0.14375") and found["biased"] is True
    assert document["verdict"]["per_strategy"] == {"breakout_24h": "biased", "dip_reversion": "go"}
    assert document["counts"]["by_strategy"]["breakout_24h"]["signal_rejections"] == {"price_deviation": 115}


def noisy(strategy):
    """600 pairs whose shadows swing 50 % up or down by day: the MDE is far above 3 points."""
    return [pair_input(i.entry.record.mint, strategy=strategy, slot=i.entry.record.slot, signal=i.signal,
                       shadow_rets=["0.5" if i.entry.day.toordinal() % 2 else "-0.5"] * 20)
            for i in bulk_inputs(600, strategy=strategy)]


def test_each_strategy_is_judged_with_its_own_mde():
    document = report_of(bulk_inputs(600, strategy="breakout_24h") + noisy("dip_reversion")).document
    assert D(document["mde"]["breakout_24h"]["value"]) < D("0.03") < D(document["mde"]["dip_reversion"]["value"])
    assert document["verdict"]["per_strategy"] == {"breakout_24h": "go", "dip_reversion": "inconclusive"}


def test_the_days_without_coverage_are_left_out_of_the_statistics_and_counted():
    inputs = both(600)
    low = {pair.entry.day for pair in evaluation_of(inputs).pairs[:2]}
    document = report_of(inputs, low_days=low).document
    excluded = document["coverage"]["excluded_pairs"]["low_coverage"]
    assert excluded > 0 and set(document["coverage"]["excluded_days"].values()) == {"low_coverage"}
    assert sum(document["assessment"][s]["n_entries"] for s in BOTH) == 1200 - excluded
    assert document["sensitivities"]["breakout_24h"]["low_coverage_days_included"]["n"] == 600


def inexact():
    return Reconciliation(run_id="run", exact=False, n_run=1200, n_evaluator=1200, n_matched=1199,
                          only_in_run=("breakout_24h|gone|1",), only_in_evaluator=(), json_differs=(), outcomes=(), warnings=())


def test_a_missing_or_inexact_conciliation_is_unreconciled_and_never_a_go():
    for found in (None, inexact()):
        document = report_of(both(), reconciliation=found).document                  # a clean go otherwise
        verdict = document["verdict"]
        assert verdict["reconciled"] is False and verdict["overall"] == "unreconciled" and verdict["go_for"] == []
        assert set(verdict["per_strategy"].values()) == {"unreconciled"}
        assert {document["assessment"][s]["verdict"] for s in BOTH} == {"unreconciled"}


# ------------------------------------------------------------------------------------------------- the blind check

def test_the_check_does_not_move_with_the_returns_of_the_signals():
    one, two = (check_of(both(120, signal_ret=ret)) for ret in ("0.30", "-0.90"))
    assert one.document == two.document and one.shadow_returns == two.shadow_returns
    text = canonical_json(one.document)
    for word in ("ret_signal", "mean_signal", "verdict", "rules", "break_even", "unseen"):
        assert word not in text


def test_the_check_publishes_what_the_mde_saw_with_its_hashes(tmp_path):
    check = check_of(both(120))
    paths = write_check(check, tmp_path)
    assert [p.name for p in paths] == [CHECK_FILE, SHADOW_RETURNS_FILE] and len(list(tmp_path.iterdir())) == 2
    assert hashlib.sha256(paths[1].read_bytes()).hexdigest() == check.document["meta"]["shadow_returns_sha256"]
    for strategy, returns in json.loads(paths[1].read_text()).items():
        assert hashlib.sha256(canonical_json(returns).encode()).hexdigest() == (
            check.document["strategies"][strategy]["mde"]["shadow_returns_sha256"])
        assert {r for day in returns.values() for r in day} == {format(with_risk(r), "f") for r in ("0.02", "0.03", "0.04")}


def test_the_mde_uses_the_first_valid_shadow_by_rank(monkeypatch):
    seen = []
    monkeypatch.setattr(report_module, "mde_from_shadows", lambda returns: seen.append(returns))
    check_of([pair_input("mintA", shadow_rets=[rejected(), "0.07"] + ["0.02"] * 18)])
    assert [r for day in seen[0].values() for r in day] == [with_risk("0.07")]


def test_the_opening_is_due_only_with_both_strategies_ready_and_an_exact_conciliation():
    ready = check_of(both())
    assert ready.open_now and all(ready.document["strategies"][s]["ready"] for s in BOTH)
    assert not check_of(both(), reconciliation=inexact()).open_now
    assert not check_of(bulk_inputs(600, strategy="breakout_24h")).open_now               # the other one has nothing
    assert not check_of(bulk_inputs(600, strategy="breakout_24h") + noisy("dip_reversion")).open_now
    early = check_of(both(), end=NOW + timedelta(weeks=8) - timedelta(seconds=1))
    assert not early.open_now and early.document["strategies"]["breakout_24h"]["sample"]["span_days"]["enough"] is False


def test_the_last_week_orders_the_opening_whatever_the_sample():
    last = check_of(both(10), end=NOW + timedelta(weeks=26))
    assert last.open_now and last.document["decision"]["last_week"] is True
    assert not check_of(both(10), end=NOW + timedelta(weeks=26) - timedelta(seconds=1)).open_now


def test_a_stale_copy_does_not_order_the_opening_and_says_so():
    end = NOW + timedelta(weeks=9)
    assert check_of(both(), end=end, last_row_at=end - timedelta(hours=24)).open_now
    stale = check_of(both(), end=end, last_row_at=end - timedelta(hours=24, seconds=1))
    assert not stale.open_now and stale.document["decision"]["copy_reaches_end"] is False


def test_the_exclusion_rates_are_judged_only_on_the_trusted_days():
    good = both()
    bad_day = max(i.entry.day for i in good) + timedelta(days=1)
    rejects = [pair_input(f"bad{n}", slot=BASE + 288 * 45 + 6 + n, signal=rejected()) for n in range(100)]
    assert {i.entry.day for i in rejects} == {bad_day}
    trusted = report_of(good + rejects).document["verdict"]["per_strategy"]["breakout_24h"]
    low = report_of(good + rejects, low_days={bad_day}).document
    assert trusted == "biased" and low["verdict"]["per_strategy"]["breakout_24h"] == "go"
    assert low["counts"]["by_strategy"]["breakout_24h"]["states"]["signal_no_entry"] == 100   # still counted


def test_only_an_intact_check_that_orders_it_can_open(tmp_path):
    path, _ = write_check(check_of(both()), tmp_path)
    assert load_check(path)["decision"]["open_now"] is True
    text = path.read_text()
    path.write_text(text.replace('"n_run":1200', '"n_run":1201'))
    with pytest.raises(OpeningRefused, match="own hash"):
        load_check(path)
    waiting, _ = write_check(check_of(both(10)), tmp_path / "waiting")
    with pytest.raises(OpeningRefused, match="keep collecting"):
        load_check(waiting)
    for text in ("", "[]", "{}"):
        path.write_text(text)
        with pytest.raises(OpeningRefused, match="readable"):
            load_check(path)


def test_the_opening_is_registered_before_it_starts_and_happens_once(tmp_path):
    registry, out = tmp_path / "data" / "opened.json", tmp_path / "out"
    check, other = {"check_sha256": "a" * 64}, {"check_sha256": "b" * 64}
    begin_opening(registry, check, out)
    assert registry.exists()
    begin_opening(registry, check, out)                                              # it died without a report: same again
    for again, where in ((check, tmp_path / "elsewhere"), (other, out)):
        with pytest.raises(OpeningRefused, match="already opened"):
            begin_opening(registry, again, where)
    write_outputs(report_of(both(40)), out)
    with pytest.raises(OpeningRefused, match="already exists"):
        begin_opening(registry, check, out)
    registry.write_text("damaged")
    with pytest.raises(OpeningRefused, match="already opened"):
        begin_opening(registry, check, tmp_path / "new")                              # a damaged mark is still a mark


def test_the_opening_must_be_the_same_evaluation_as_the_check(tmp_path):
    evaluation = evaluation_of(both())
    check = load_check(write_check(build_check(evaluation, SETTINGS), tmp_path)[0])
    verify_same_evaluation(check, evaluation, SETTINGS)
    with pytest.raises(OpeningRefused, match="options"):
        verify_same_evaluation(check, evaluation_of(both(), seed=8), SETTINGS)
    with pytest.raises(OpeningRefused, match="to"):
        verify_same_evaluation(check, evaluation_of(both(), end=NOW + timedelta(days=61)), SETTINGS)
    with pytest.raises(OpeningRefused, match="settings"):
        verify_same_evaluation(check, evaluation, MemecoinSettings(plan_stop_pct=12))


# ----------------------------------------------------------------------------------------------------- determinism

def test_the_hash_does_not_depend_on_the_order_the_signals_arrive_in():
    inputs = both(60)
    shuffled = list(inputs)
    random.Random(3).shuffle(shuffled)
    assert report_of(inputs).report_sha256 == report_of(shuffled).report_sha256
    assert check_of(inputs).check_sha256 == check_of(shuffled).check_sha256
    assert report_of(inputs).report_sha256 != report_of(inputs, seed=8).report_sha256


# ------------------------------------------------------------------------------------------ end to end (real data)

def test_a_real_evaluation_is_reproducible_bit_for_bit_and_the_cache_and_chunking_do_not_matter(feed_world, tmp_path):
    def evaluate(scratch, label, **kwargs):
        options = EvalOptions(feed_world.start, feed_world.end, SEED, run_id=feed_world.run_id, bootstrap=50, **kwargs)
        evaluation = run_evaluation(feed_world.settings, feed_world.backup, tmp_path / scratch, options)
        report = build_report(evaluation, feed_world.settings)
        write_outputs(report, tmp_path / f"out-{label}")
        return evaluation, report

    first, report = evaluate("scratch", "first")
    second, again = evaluate("scratch", "second")                                    # pass A comes from the cache
    chunked, other = evaluate("fresh", "third", series_batch=1)                      # a new scratch, chunked differently
    assert not first.cache_hit and second.cache_hit and not chunked.cache_hit
    assert report.report_sha256 == again.report_sha256 == other.report_sha256
    outputs = sorted((tmp_path).glob("out-*/edge_report.json"))
    assert len(outputs) == 3 and len({p.read_bytes() for p in outputs}) == 1
    assert len({p.read_bytes() for p in tmp_path.glob("out-*/signals.jsonl")}) == 1
    text = outputs[0].read_text()
    assert str(tmp_path) not in text and "cache" not in text.lower()               # no path, no cache state
    document = report.document
    assert document["verdict"]["overall"] == "insufficient"                           # two signals: nothing to conclude
    assert document["reconciliation"]["exact"] is True and document["counts"]["states"]["valid"] == 2
    assert document["assessment"]["breakout_24h"]["n_entries"] == 1                  # a trusted day: covered 99 %
