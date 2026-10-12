"""The whole evaluation on a small synthetic feed: pass A with its cache, pass B, rug draws, pairs, conciliation."""

import json
import shutil
from decimal import Decimal

import pytest
from edge_run_helpers import SEED, only_files, without_operator_tables

from prediction_engine.memecoin.edge.reconcile import RunNotFound
from prediction_engine.memecoin.edge.rug import entry_draw, rugged
from prediction_engine.memecoin.edge.run import (
    FIXED_RATES,
    EvalOptions,
    pass_a_key,
    record_from_json,
    run_evaluation,
)
from prediction_engine.memecoin.edge.source import SourceChanged, SourceIsLive
from prediction_engine.memecoin.edge.stats import PAIR_STATES
from prediction_engine.memecoin.operator_storage import to_json

D = Decimal


def options(feed_world, **kwargs):
    fields = {"start": feed_world.start, "end": feed_world.end, "seed": SEED, "run_id": feed_world.run_id, "bootstrap": 50}
    fields.update(kwargs)
    return EvalOptions(**fields)


@pytest.fixture(scope="module")
def first(feed_world, tmp_path_factory):
    scratch = tmp_path_factory.mktemp("scratch")
    return scratch, run_evaluation(feed_world.settings, feed_world.backup, scratch, options(feed_world))


def test_the_signals_are_the_real_ones_and_reconcile_exactly_with_the_run(first, feed_world):
    _, ev = first
    assert [e.record.signal_id.split("|")[0] for e in ev.entries] == ["breakout_24h", "dip_reversion"]
    assert ev.reconciliation.exact and ev.reconciliation.n_matched == 2 and ev.reconciliation.warnings == ()
    assert ev.settings_fingerprint and ev.source_sha256 and ev.series_sha256
    assert dict(ev.strategy_versions) == {"breakout_24h": "1", "dip_reversion": "1"}


def test_the_pairs_are_valid_not_vacuously_and_every_state_is_a_known_one(first):
    _, ev = first
    assert {p.state for p in ev.pairs} <= set(PAIR_STATES)
    valid = [p for p in ev.pairs if p.state == "valid"]
    assert len(valid) == 2 and all(p.n_valid_shadows == 13 for p in valid)          # 12 flat coins + the other signal's coin
    assert all(p.signal.ret is not None and p.signal.exit_at is not None for p in valid)


def test_the_rug_is_drawn_per_entry_from_the_real_entry_slot_at_every_rate(first, feed_world):
    _, ev = first
    assert set(ev.pairs[0].signal_rugged) == set(FIXED_RATES)
    pair = ev.pairs[0]
    draw = entry_draw(SEED, "signal", pair.entry.record.strategy, pair.entry.record.mint, pair.signal.entry_slot)
    assert pair.signal_rugged == {rate: rugged(draw, rate) for rate in FIXED_RATES}
    shadow = pair.shadows[0]
    sdraw = entry_draw(SEED, "shadow", pair.entry.record.strategy, shadow.pick.mint, shadow.result.entry_slot)
    assert shadow.rugged_at == {rate: rugged(sdraw, rate) for rate in FIXED_RATES}


def test_extra_rates_are_added_to_the_three_fixed_ones_and_pool_mode_draws_nothing(feed_world, tmp_path):
    ev = run_evaluation(feed_world.settings, feed_world.backup, tmp_path, options(feed_world, rug_rates=(D("0.1"),), rug_mode="pool"))
    assert set(ev.pairs[0].signal_rugged) == {D("0.005"), D("0.02"), D("0.05"), D("0.1")}
    assert not any(any(s.rugged_at.values()) for p in ev.pairs for s in p.shadows)
    assert not any(p.signal_rugged[D("0.1")] for p in ev.pairs)


def test_the_rates_are_normalised_so_their_text_has_one_spelling(feed_world):
    rates = options(feed_world, rug_rates=(D("0.050"), D("0.10"), D("0.1"))).rates
    assert [format(rate, "f") for rate in rates] == ["0.005", "0.02", "0.05", "0.1"]


def test_the_unseen_policies_are_all_evaluated_and_the_run_uses_one_of_them(first, feed_world, tmp_path):
    _, ev = first
    assert set(ev.inputs_by_policy) == {"surcharge_0", "surcharge_30", "total_loss"}
    assert ev.inputs is ev.inputs_by_policy["surcharge_30"]
    total = run_evaluation(feed_world.settings, feed_world.backup, tmp_path, options(feed_world, unseen_mode="total_loss"))
    assert total.inputs is total.inputs_by_policy["total_loss"]


def test_pass_a_is_cached_by_copy_range_seed_k_and_versions(first, feed_world):
    scratch, ev = first
    again = run_evaluation(feed_world.settings, feed_world.backup, scratch, options(feed_world, rug_rates=(D("0.1"),)))
    assert not ev.cache_hit and again.cache_hit                                      # only pass B was repeated
    assert again.entries == ev.entries and again.series_sha256 == ev.series_sha256
    key = pass_a_key(ev.source_sha256, feed_world.settings, options(feed_world))
    assert key == pass_a_key(ev.source_sha256, feed_world.settings, options(feed_world, rug_rates=(D("0.1"),), bootstrap=7))
    assert key != pass_a_key(ev.source_sha256, feed_world.settings, options(feed_world, seed=1))
    assert key != pass_a_key(ev.source_sha256, feed_world.settings, options(feed_world, k=15))
    assert key != pass_a_key(ev.source_sha256, feed_world.settings, options(feed_world, min_candidates=5))
    assert key != pass_a_key(ev.source_sha256, feed_world.settings, options(feed_world, end=feed_world.end.replace(year=2027)))
    assert key != pass_a_key("0" * 64, feed_world.settings, options(feed_world))
    changed = feed_world.settings.model_copy(update={"latency_seconds": 6})
    assert key != pass_a_key(ev.source_sha256, changed, options(feed_world))


def test_a_different_k_does_not_reuse_the_shadows_of_the_cache(first, feed_world):
    scratch, _ = first
    other = run_evaluation(feed_world.settings, feed_world.backup, scratch, options(feed_world, k=11))
    assert not other.cache_hit and all(len(e.shadows) == 11 for e in other.entries)


def test_a_truncated_series_is_never_reused_even_with_its_manifest(feed_world, tmp_path):
    scratch = tmp_path / "s"
    ev = run_evaluation(feed_world.settings, feed_world.backup, scratch, options(feed_world))
    series = next(scratch.glob("pass-a-*.db"))
    series.write_bytes(b"")                                                          # a crashed or truncated series
    redo = run_evaluation(feed_world.settings, feed_world.backup, scratch, options(feed_world))
    assert not redo.cache_hit and redo.series_sha256 == ev.series_sha256 and redo.entries == ev.entries


def test_a_record_survives_the_json_round_trip_the_conciliation_needs(first):
    _, ev = first
    for entry in ev.entries:
        rebuilt = record_from_json(entry.record_json)
        assert rebuilt == entry.record and to_json(rebuilt) == entry.record_json


def test_the_evaluation_writes_nothing_outside_the_scratch_directory(feed_world, tmp_path):
    folder = feed_world.backup.parent
    before = only_files(folder)
    run_evaluation(feed_world.settings, feed_world.backup, tmp_path / "scratch", options(feed_world))
    assert only_files(folder) == before and only_files(tmp_path)                      # and the scratch got its files


def test_the_series_content_does_not_depend_on_how_its_writes_are_chunked(feed_world, tmp_path):
    one = run_evaluation(feed_world.settings, feed_world.backup, tmp_path / "a", options(feed_world, series_batch=1))
    seven = run_evaluation(feed_world.settings, feed_world.backup, tmp_path / "b", options(feed_world, series_batch=7))
    assert one.series_sha256 == seven.series_sha256 and one.pairs == seven.pairs


def test_an_unknown_run_is_an_error_and_no_run_means_no_conciliation(feed_world, tmp_path):
    with pytest.raises(RunNotFound):
        run_evaluation(feed_world.settings, feed_world.backup, tmp_path, options(feed_world, run_id="nope"))
    assert not list(tmp_path.glob("pass-a-*"))                                        # refused before any pass ran
    assert run_evaluation(feed_world.settings, feed_world.backup, tmp_path, options(feed_world, run_id=None)).reconciliation is None


def test_a_latency_the_evaluator_cannot_replicate_is_refused_before_anything_runs(feed_world, tmp_path):
    bad = feed_world.settings.model_copy(update={"latency_seconds": 300})
    with pytest.raises(ValueError, match="latency_seconds"):
        run_evaluation(bad, feed_world.backup, tmp_path, options(feed_world))
    assert not list(tmp_path.glob("*"))                                              # not even a scratch copy


def test_a_live_database_is_refused(feed_world, tmp_path):
    live = tmp_path / "live.backup"
    shutil.copyfile(feed_world.backup, live)
    (tmp_path / "live.backup-wal").write_bytes(b"x" * 32)
    with pytest.raises(SourceIsLive):
        run_evaluation(feed_world.settings, live, tmp_path / "scratch", options(feed_world))


def test_an_original_that_changes_while_it_runs_is_an_error(feed_world, tmp_path, monkeypatch):
    mine = tmp_path / "mine.backup"
    shutil.copyfile(feed_world.backup, mine)
    from prediction_engine.memecoin.edge import run as run_module

    real = run_module.evaluate_inputs

    def touch_then_evaluate(*args, **kwargs):
        with mine.open("ab") as handle:
            handle.write(b"\0")
        return real(*args, **kwargs)

    monkeypatch.setattr(run_module, "evaluate_inputs", touch_then_evaluate)
    with pytest.raises(SourceChanged):
        run_evaluation(feed_world.settings, mine, tmp_path / "scratch", options(feed_world))


# ------------------------------------------------------------------------------------------------- cache robustness

def bad_decimal(text):
    """The manifest with a record whose Decimal field is not a number (still valid JSON)."""
    data = json.loads(text)
    record = json.loads(data["entries"][0]["record"])
    record["price_usd"] = "not-a-number"
    data["entries"][0]["record"] = json.dumps(record)
    return json.dumps(data)


@pytest.mark.parametrize("damage", ["truncated", "missing_key", "not_a_dict", "bad_entry", "bad_decimal"])
def test_a_damaged_manifest_is_a_cache_miss_and_the_result_equals_a_clean_run(feed_world, tmp_path, damage):
    scratch = tmp_path / "s"
    clean = run_evaluation(feed_world.settings, feed_world.backup, scratch, options(feed_world))
    manifest = next(scratch.glob("pass-a-*.json"))
    text = manifest.read_text()
    manifest.write_text({"truncated": text[: len(text) // 2], "missing_key": "{}", "not_a_dict": "[1, 2]",
                         "bad_entry": text.replace('"n_candidates": ', '"n_candidates_": ', 1),
                         "bad_decimal": bad_decimal(text)}[damage])
    redo = run_evaluation(feed_world.settings, feed_world.backup, scratch, options(feed_world))
    assert not redo.cache_hit and redo.entries == clean.entries and redo.pairs == clean.pairs
    assert redo.series_sha256 == clean.series_sha256
    again = run_evaluation(feed_world.settings, feed_world.backup, scratch, options(feed_world))
    assert again.cache_hit and again.pairs == clean.pairs                             # the rewritten manifest is good


def test_the_manifest_is_written_atomically(feed_world, tmp_path, monkeypatch):
    def refuse(src, dst):
        raise OSError("disk full at the rename")

    monkeypatch.setattr("os.replace", refuse)
    with pytest.raises(OSError, match="rename"):
        run_evaluation(feed_world.settings, feed_world.backup, tmp_path / "s", options(feed_world))
    assert not list((tmp_path / "s").glob("pass-a-*.json"))                           # never a half-written manifest
    assert not list((tmp_path / "s").glob("*.tmp"))


def test_the_series_is_closed_when_pass_a_fails(feed_world, tmp_path, monkeypatch):
    from prediction_engine.memecoin.edge import run as run_module

    closed = []
    real_close = run_module.SeriesStore.close

    def spy(self):
        closed.append(self)
        real_close(self)

    def boom(*args, **kwargs):
        raise RuntimeError("pass A crashed")

    monkeypatch.setattr(run_module.SeriesStore, "close", spy)
    monkeypatch.setattr(run_module, "collect", boom)
    with pytest.raises(RuntimeError, match="crashed"):
        run_evaluation(feed_world.settings, feed_world.backup, tmp_path / "s", options(feed_world))
    assert len(closed) == 1


def test_a_run_id_against_a_backup_without_operator_tables_is_run_not_found(feed_world, tmp_path):
    copy = without_operator_tables(feed_world, tmp_path)
    with pytest.raises(RunNotFound, match="operator-run"):
        run_evaluation(feed_world.settings, copy, tmp_path / "scratch", options(feed_world))
