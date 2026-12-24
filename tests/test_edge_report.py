"""The report: every section of the spec, a verdict computed by the report, one MDE per strategy from its shadows alone,
a stable hash."""

import hashlib
import json
import random
from decimal import Decimal

import pytest
from edge_pair_helpers import bulk_inputs, closed, evaluation_of, pair_input, rejected
from edge_run_helpers import SEED
from slot_helpers import BASE

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.edge import report as report_module
from prediction_engine.memecoin.edge.reconcile import Reconciliation
from prediction_engine.memecoin.edge.report import (
    LIMITS,
    REPORT_FILE,
    SHADOW_RETURNS_FILE,
    SIGNALS_FILE,
    build_report,
    canonical_json,
    jsonable,
    mde_seed,
    report_hash_of_file,
    write_outputs,
)
from prediction_engine.memecoin.edge.run import EvalOptions, run_evaluation

D = Decimal
SETTINGS = MemecoinSettings()
SECTIONS = {"schema", "meta", "counts", "coverage", "results", "assessment", "unseen_forms", "fill_delay",
            "sensitivities", "mde", "verdict", "reconciliation", "limits", "report_sha256"}


def report_of(inputs, **kwargs):
    return build_report(evaluation_of(inputs, **kwargs), SETTINGS)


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
            "options", "variants_tried"} <= set(meta)
    assert meta["options"]["rug_rates"] == ["0.005", "0.02", "0.05"] and meta["variants_tried"] == 1
    assert meta["versions"] == {
        "strategies": {"breakout_24h": "1", "dip_reversion": "1"}, "pass_a": "pass-a-1", "report_schema": "edge-report-1",
        "schema_version": 9,
        "tags": {"shadow": "shadow-v2", "rug": "rug-entry-v2", "bootstrap": "bootstrap-v2", "mde": "mde-v2",
                 "null": "random_eligible-v2"}}
    assert meta["settings"]["values"]["entry_size_sol"] == "0.025" and "jupiter_api_key" not in canonical_json(document)
    assert "seed" not in meta["settings"]["values"] and meta["settings"]["values"]["v2_null_seed"] is None  # unset: null
    fixed = build_report(evaluation_of(both(40)), MemecoinSettings(v2_null_seed=20261012)).document
    assert fixed["meta"]["settings"]["values"]["v2_null_seed"] == "20261012"         # the real seed setting
    assert set(document["limits"]) == set(LIMITS) and "entry_delay" in document["limits"]
    assert set(document["counts"]["by_strategy"]["breakout_24h"]) >= {
        "states", "signal_rejections", "shadow_rejections", "censored_signals", "censored_shadows", "exclusion"}
    assert set(document["unseen_forms"]["breakout_24h"]) == {"total_loss", "recovered", "excluded"}
    assert set(document["sensitivities"]["breakout_24h"]) == {
        "no_lock", "not_traded_is_zero", "low_coverage_days_included", "liquidity_terciles", "move_24h_terciles",
        "unseen_policy", "usd"}
    assert set(document["sensitivities"]["breakout_24h"]["unseen_policy"]) == {"surcharge_0", "surcharge_30", "total_loss"}
    assert set(document["results"]["dip_reversion"]) == {"0.005", "0.02", "0.05"}
    assert set(document["fill_delay"]) == {"signal_seconds", "shadow_seconds"}
    assert document["reconciliation"] is None


def test_the_hash_is_the_sha256_of_the_canonical_report_without_it(tmp_path):
    report = report_of(both(40))
    paths = write_outputs(report, tmp_path / "out")
    assert {p.name for p in paths} == {REPORT_FILE, SIGNALS_FILE, SHADOW_RETURNS_FILE}
    assert len(list((tmp_path / "out").iterdir())) == 3
    assert report_hash_of_file(paths[0]) == report.report_sha256 == report.document["report_sha256"]
    returns_file = tmp_path / "out" / SHADOW_RETURNS_FILE                           # what the MDEs saw, hash included
    assert hashlib.sha256(returns_file.read_bytes()).hexdigest() == report.document["meta"]["shadow_returns_sha256"]
    by_strategy = json.loads(returns_file.read_text())
    assert set(by_strategy) == {"breakout_24h", "dip_reversion"} and "ret_signal" not in returns_file.read_text()
    for strategy, returns in by_strategy.items():                                    # each MDE's input, hashed alone
        assert returns and hashlib.sha256(canonical_json(returns).encode()).hexdigest() == (
            report.document["mde"][strategy]["shadow_returns_sha256"])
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
    _, signals, _ = write_outputs(report, tmp_path)
    lines = [json.loads(line) for line in signals.read_text().splitlines()]
    assert len(lines) == 82 == report.document["counts"]["signals"]
    by_id = {line["signal_id"]: line for line in lines}
    assert by_id[f"breakout_24h|mintX|{BASE + 7}"]["state"] == "thin_universe"
    rejected_line = by_id[f"breakout_24h|mintR|{BASE + 8}"]
    assert rejected_line["state"] == "signal_no_entry" and rejected_line["exclusion_reason"] == "slippage"
    assert rejected_line["by_rate"]["0.02"] is None
    valid = next(line for line in lines if line["state"] == "valid")
    assert set(valid["by_rate"]) == {"0.005", "0.02", "0.05"} and len(valid["shadows"]) == 20
    assert report.document["meta"]["signals_sha256"] == report.signals_sha256


# ----------------------------------------------------------------------------------------------- the prior verdict

def test_a_clean_large_sample_is_a_go_computed_by_the_report():
    document = report_of(both()).document
    assert document["verdict"]["prior"] == "go" and document["verdict"]["go_for"] == ["breakout_24h", "dip_reversion"]
    for strategy in ("breakout_24h", "dip_reversion"):
        found = document["assessment"][strategy]
        assert found["verdict"] == "go" and found["n_entries"] == 600 and found["n_days"] == 30
        assert not any(d["triggered"] for d in found["discards"].values())
        assert D(found["ci"][1]) > 0
    for strategy in ("breakout_24h", "dip_reversion"):
        assert D(document["mde"][strategy]["value"]) < D("0.03") and document["mde"][strategy]["n_signals"] == 600


def test_one_losing_strategy_is_a_no_go_and_the_go_is_only_for_the_other():
    inputs = bulk_inputs(600, strategy="breakout_24h") + bulk_inputs(600, strategy="dip_reversion", signal_ret="-0.05")
    document = report_of(inputs).document
    assert document["verdict"]["prior"] == "go" and document["verdict"]["go_for"] == ["breakout_24h"]
    assert document["verdict"]["per_strategy"] == {"breakout_24h": "go", "dip_reversion": "no_go"}
    discards = document["assessment"]["dip_reversion"]["discards"]
    assert {name for name, d in discards.items() if d["triggered"]} == {
        "ic", "cost", "best_5pct", "rug", "halves"}                                    # negative return and negative difference


def test_a_range_without_signals_gives_a_complete_report_and_no_conclusion():
    document = report_of([]).document
    assert set(document) == SECTIONS and document["verdict"]["prior"] == "insufficient"
    assert document["counts"]["signals"] == 0
    assert document["mde"] == {strategy: {"value": None, "n_signals": 0, "seed": mde_seed(7, strategy),
                                          "shadow_returns_sha256": hashlib.sha256(b"{}").hexdigest()}
                               for strategy in ("breakout_24h", "dip_reversion")}
    assert document["results"]["breakout_24h"]["0.02"]["n"] == 0 and document["results"]["breakout_24h"]["0.02"]["ci"] is None
    assert document["assessment"]["dip_reversion"]["ci"] is None
    assert document["fill_delay"]["signal_seconds"] == {"n": 0, "min": None, "median": None, "max": None}


def test_too_little_data_is_insufficient_whatever_else_looks_like():
    document = report_of(both(10)).document
    assert document["verdict"]["prior"] == "insufficient"
    assert document["assessment"]["breakout_24h"]["insufficient"] is True


def test_a_gap_over_ten_points_between_the_exclusion_rates_marks_the_verdict_biased():
    inputs = bulk_inputs(800, strategy="breakout_24h", rejected_every=7) + bulk_inputs(600, strategy="dip_reversion")
    document = report_of(inputs).document
    found = document["counts"]["by_strategy"]["breakout_24h"]["exclusion"]
    assert D(found["gap"]) == D("0.14375") and found["biased"] is True and document["verdict"]["biased"] is True
    assert document["assessment"]["breakout_24h"]["discards"]["bias"]["triggered"] is True
    assert document["verdict"]["per_strategy"]["breakout_24h"] == "no_go"
    assert document["counts"]["by_strategy"]["breakout_24h"]["signal_rejections"] == {"price_deviation": 115}


def test_an_mde_above_three_points_makes_the_prior_verdict_inconclusive():
    noisy = [pair_input(item.entry.record.mint, strategy=item.entry.record.strategy, slot=item.entry.record.slot,
                        signal=item.signal, shadow_rets=["0.5", "-0.5"] * 10) for item in both(600)]
    document = report_of(noisy).document
    assert all(D(block["value"]) > D("0.03") for block in document["mde"].values())
    assert document["verdict"]["prior"] == "inconclusive"
    assert set(document["verdict"]["per_strategy"].values()) == {"inconclusive"}


def test_the_days_without_coverage_are_left_out_of_the_statistics_and_counted():
    inputs = both(600)
    low = {pair.entry.day for pair in evaluation_of(inputs).pairs[:2]}
    document = report_of(inputs, low_days=low).document
    excluded = document["coverage"]["excluded_pairs"]["low_coverage"]
    assert excluded > 0 and set(document["coverage"]["excluded_days"].values()) == {"low_coverage"}
    assert document["assessment"]["breakout_24h"]["n_entries"] + document["assessment"]["dip_reversion"]["n_entries"] == 1200 - excluded
    included = document["sensitivities"]["breakout_24h"]["low_coverage_days_included"]["n"]
    assert included == 600                                                             # the sensitivity brings them back


def reconciliation(exact):
    return Reconciliation(run_id="run", exact=exact, n_run=1200, n_evaluator=1200, n_matched=1200 if exact else 1199,
                          only_in_run=() if exact else ("breakout_24h|gone|1",), only_in_evaluator=(), json_differs=(),
                          outcomes=(), warnings=())


def test_an_exact_conciliation_or_none_leaves_the_verdict_reconciled():
    for found in (None, reconciliation(True)):
        document = report_of(both(), reconciliation=found).document
        assert document["verdict"]["reconciled"] is True and document["verdict"]["prior"] == "go"
        assert '"go"' in canonical_json(document)


def test_an_inexact_conciliation_forces_every_verdict_to_unreconciled_and_never_a_go():
    document = report_of(both(), reconciliation=reconciliation(False)).document       # a clean go otherwise
    verdict = document["verdict"]
    assert verdict["reconciled"] is False and verdict["prior"] == "unreconciled" and verdict["go_for"] == []
    assert verdict["per_strategy"] == {"breakout_24h": "unreconciled", "dip_reversion": "unreconciled"}
    assert {document["assessment"][s]["verdict"] for s in ("breakout_24h", "dip_reversion")} == {"unreconciled"}
    assert '"go"' not in canonical_json(document) and document["reconciliation"]["exact"] is False


# ------------------------------------------------------------------------------------------------ the MDE per strategy

def test_each_strategy_gets_its_own_mde_from_its_own_shadow_returns_only(monkeypatch):
    calls = []
    real = report_module.mde_from_shadows

    def spy(shadow_returns, **kwargs):
        calls.append((shadow_returns, kwargs))
        return real(shadow_returns, **kwargs)

    monkeypatch.setattr(report_module, "mde_from_shadows", spy)
    sentinel = "0.123456789"
    document = report_of(bulk_inputs(120, strategy="breakout_24h", signal_ret=sentinel)
                         + bulk_inputs(90, strategy="dip_reversion", signal_ret=sentinel)).document
    assert len(calls) == 2                                                             # once per strategy
    seeds = {mde_seed(7, "breakout_24h"), mde_seed(7, "dip_reversion")}
    assert len(seeds) == 2 and {kwargs["seed"] for _, kwargs in calls} == seeds      # one stream per strategy
    assert all(kwargs == {"seed": kwargs["seed"], "bootstrap": 50} for _, kwargs in calls)
    for returns, _ in calls:
        flat = {r for signals in returns.values() for rets in signals for r in rets}
        assert flat <= {D("0.02"), D("0.03"), D("0.04")} and D(sentinel) not in flat   # nothing of the signal
    assert sorted(sum(len(s) for s in returns.values()) for returns, _ in calls) == [90, 120]   # never pooled
    assert document["mde"]["breakout_24h"]["n_signals"] == 120 and document["mde"]["dip_reversion"]["n_signals"] == 90
    assert document["mde"]["dip_reversion"]["seed"] == mde_seed(7, "dip_reversion")
    assert all(len(block["shadow_returns_sha256"]) == 64 for block in document["mde"].values())


def test_an_underpowered_strategy_is_inconclusive_even_when_the_other_one_is_well_powered():
    noisy = [pair_input(item.entry.record.mint, strategy="dip_reversion", slot=item.entry.record.slot,
                        signal=closed("-0.05"), shadow_rets=["0.4", "-0.4"] * 10)
             for item in bulk_inputs(600, strategy="dip_reversion")]
    document = report_of(bulk_inputs(600, strategy="breakout_24h") + noisy).document   # pooled MDE ~2.7 %: no_go
    assert D(document["mde"]["breakout_24h"]["value"]) < D("0.03") < D(document["mde"]["dip_reversion"]["value"])
    assert document["verdict"]["per_strategy"] == {"breakout_24h": "go", "dip_reversion": "inconclusive"}


def test_one_day_of_data_gives_no_mde_and_the_hash_of_the_shadow_returns_still_exists():
    document = report_of(bulk_inputs(30, strategy="breakout_24h", days=1)).document
    assert document["mde"]["breakout_24h"]["value"] is None
    assert len(document["mde"]["breakout_24h"]["shadow_returns_sha256"]) == 64


def test_the_hash_of_the_shadow_returns_does_not_move_with_the_signal_returns():
    one = report_of(bulk_inputs(120, signal_ret="0.05")).document
    two = report_of(bulk_inputs(120, signal_ret="0.30")).document
    assert one["mde"] == two["mde"] and one["meta"]["shadow_returns_sha256"] == two["meta"]["shadow_returns_sha256"]


# ----------------------------------------------------------------------------------------------------- determinism

def test_the_hash_does_not_depend_on_the_order_the_signals_arrive_in():
    inputs = both(60)
    shuffled = list(inputs)
    random.Random(3).shuffle(shuffled)
    assert report_of(inputs).report_sha256 == report_of(shuffled).report_sha256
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
    assert document["verdict"]["prior"] == "insufficient"                           # two signals: nothing to conclude
    assert document["reconciliation"]["exact"] is True and document["counts"]["states"]["valid"] == 2
    assert document["assessment"]["breakout_24h"]["n_entries"] == 1                  # a trusted day: covered 99 %
