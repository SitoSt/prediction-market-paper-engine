"""Reconciliation of pass A with an operator run: same signals and same record_json, or a typed difference."""

from dataclasses import replace
from datetime import timedelta

import pytest
from edge_helpers import write_series
from memecoin_helpers import NOW
from operator_helpers import op_settings

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.edge.collect import collect
from prediction_engine.memecoin.edge.reconcile import RunNotFound, reconcile
from prediction_engine.memecoin.edge.series import SeriesStore
from prediction_engine.memecoin.operator_run import replay_range
from prediction_engine.memecoin.operator_storage import OperatorStore
from prediction_engine.memecoin.replay import settings_fingerprint
from prediction_engine.memecoin.slots import slot_of, slot_start
from prediction_engine.storage import Database

BASE = slot_of(NOW)
POOLS = {"poolY": "mintY", "poolZ": "mintZ"}


def moves(pool, k):
    """Y breaks its 24 h high at k=300; Z drops 15 % at k=300."""
    if k == 300:
        return {"poolY": "1.03", "poolZ": "0.85"}[pool]
    return "1.00"


@pytest.fixture
def world(tmp_path):
    """A feed with two signals, the evaluator's pass A over it and a REAL operator replay of the same range."""
    db = Database.open(tmp_path / "feed.db")
    write_series(db, POOLS, range(303), price=moves, rate="150")
    start = slot_start(BASE + 300)
    end = start + timedelta(seconds=3 * 300)
    series = SeriesStore(tmp_path / "s.db")
    result = collect(op_settings(), db, series, start=start, end=end, seed=20261012)
    target = Database.open(tmp_path / "replay.db")
    replay_range(op_settings(), db, target, run_id="r", start=start, end=end)
    yield result.entries, OperatorStore(target), start, end, target
    series.close()


def test_a_real_replay_and_the_evaluator_reconcile_exactly(world):
    entries, store, start, end, _ = world
    report = reconcile(entries, store, "r", settings=op_settings(), start=start, end=end)
    assert len(entries) == 2                                       # not vacuous
    assert report.exact and report.n_run == report.n_evaluator == report.n_matched == 2
    assert report.only_in_run == report.only_in_evaluator == () and report.json_differs == ()
    assert report.warnings == ()                                   # same settings, started at start, closed
    assert sum(count for _, count in report.outcomes) == 2


def test_a_signal_only_the_run_has_is_reported_and_not_exact(world):
    entries, store, _, _, _ = world
    report = reconcile(entries[:1], store, "r")
    assert not report.exact
    assert report.only_in_run == (entries[1].record.signal_id,) and report.only_in_evaluator == ()
    assert (report.n_run, report.n_evaluator, report.n_matched) == (2, 1, 1)


def test_a_signal_only_the_evaluator_has_is_reported_and_not_exact(world):
    entries, store, _, _, target = world
    target.connection.execute("DELETE FROM operator_signals WHERE run_id = 'r' AND signal_id = ?",
                              (entries[0].record.signal_id,))
    report = reconcile(entries, store, "r")
    assert not report.exact
    assert report.only_in_evaluator == (entries[0].record.signal_id,) and report.only_in_run == ()


def test_a_different_record_json_is_reported_with_both_texts(world):
    entries, store, _, _, target = world
    target.connection.execute("UPDATE operator_signals SET record_json = replace(record_json, '\"price_sol\"', '\"x\"')"
                              " WHERE run_id = 'r' AND signal_id = ?", (entries[0].record.signal_id,))
    report = reconcile(entries, store, "r")
    (difference,) = report.json_differs
    assert not report.exact and difference.signal_id == entries[0].record.signal_id
    assert '"price_sol"' in difference.evaluator_json and '"price_sol"' not in difference.run_json
    assert report.n_matched == 1                                   # the other signal still matches


def test_the_evaluator_json_is_recomputed_from_the_record_not_trusted(world):
    entries, store, *_ = world
    stale = replace(entries[0], record_json="{}")                  # a stale cached copy must not hide or fake a match
    assert reconcile([stale, entries[1]], store, "r").exact


def test_signals_dropped_by_the_portfolio_are_reconciled_on_id_and_json_only(world):
    entries, store, _, _, target = world
    target.connection.execute("UPDATE operator_signals SET outcome = 'risk_budget', buy_trade_id = NULL"
                              " WHERE run_id = 'r' AND signal_id = ?", (entries[0].record.signal_id,))
    report = reconcile(entries, store, "r")
    assert report.exact and dict(report.outcomes).get("risk_budget") == 1      # reported, never compared


def test_other_strategies_and_signals_outside_the_range_are_ignored(world):
    entries, store, start, end, _ = world
    record = entries[0].record
    store.record_signal("r", replace(record, signal_id="random_eligible_v2|mintY|1", strategy="random_eligible_v2",
                                     reason="random_eligible_v2"), "filled", "p9")
    store.record_signal("r", replace(record, signal_id="breakout_24h|mintY|5", slot=5,
                                     decided_at=start - timedelta(days=1)), "filled", "p8")
    assert not reconcile(entries, store, "r").exact                              # the early breakout is only in the run
    assert reconcile(entries, store, "r", start=start, end=end).exact            # the range filter drops it; null ignored


def test_an_unknown_run_is_an_error_not_an_empty_match(world):
    entries, store, *_ = world
    with pytest.raises(RunNotFound):
        reconcile(entries, store, "nope")


def test_version_and_settings_drift_only_warns(world):
    entries, store, start, _, target = world
    other = MemecoinSettings(**{**op_settings().model_dump(), "plan_stop_pct": 12})
    assert settings_fingerprint(other) != settings_fingerprint(op_settings())
    target.connection.execute("UPDATE operator_runs SET started_at = ?, status = 'running' WHERE run_id = 'r'",
                              ((start + timedelta(seconds=1)).isoformat(),))
    report = reconcile(entries, store, "r", settings=other, start=start)
    assert report.exact and len(report.warnings) == 3
    assert any("settings" in w for w in report.warnings) and any("started after" in w for w in report.warnings)
    assert any("running" in w for w in report.warnings)


def test_hand_written_rows_in_a_run_with_no_signals_reconcile_an_empty_evaluator(tmp_path):
    target = Database.open(tmp_path / "op.db")
    store = OperatorStore(target)
    with store.transaction():
        store.begin_run("q", NOW, 0, "f" * 16, ("breakout_24h",))
    report = reconcile((), store, "q")
    assert report.exact and report.n_run == report.n_evaluator == 0 and report.outcomes == ()
    assert report.n_matched == 0
