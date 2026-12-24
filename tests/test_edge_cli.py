"""`prediction-engine memecoin evaluate`: the options of the spec, usage errors, exit codes and what it writes."""

import json
import shutil
from pathlib import Path

import pytest
from edge_run_helpers import SEED, build_world, only_files, without_operator_tables

from prediction_engine.cli import build_parser, main
from prediction_engine.memecoin.edge import run as run_module
from prediction_engine.memecoin.edge.report import report_hash_of_file

SPEC_OPTIONS = {"--backup", "--from", "--to", "--run-id", "--k", "--seed", "--rug-mode", "--rug-rates", "--unseen-mode",
                "--bootstrap", "--scratch", "--out"}
VERDICT_WORDS = ("no_go", "insufficient", "inconclusive", '"go"', "verdict")


def iso(moment):
    return moment.isoformat().replace("+00:00", "Z")


def evaluate(world, out, *extra, config=None, run_id=True, seed=True):
    argv = ["memecoin", "evaluate", "--backup", str(world.backup), "--from", iso(world.start), "--to", iso(world.end),
            "--out", str(out), "--bootstrap", "50"]
    if seed:
        argv += ["--seed", str(SEED)]
    if run_id:
        argv += ["--run-id", world.run_id]
    if config is not None:
        argv += ["--config", str(config)]
    return main([*argv, *extra])


def config_file(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


# ------------------------------------------------------------------------------------------------------- the parser

def subparser(name):
    """The argparse parser of `memecoin <name>` (argparse has no public way to get it)."""
    top = build_parser()._subparsers._group_actions[0].choices["memecoin"]
    return top._subparsers._group_actions[0].choices[name]


def test_the_command_takes_exactly_the_options_of_the_spec_plus_the_common_ones():
    options = {s for action in subparser("evaluate")._actions for s in action.option_strings} - {"-h", "--help"}
    assert options == SPEC_OPTIONS | {"--config", "--data-dir"}                      # the last two come from `common`
    args = build_parser().parse_args(["memecoin", "evaluate", "--backup", "b", "--from", "x", "--to", "y", "--out", "o"])
    assert args.memecoin_command == "evaluate"
    assert (args.k, args.rug_mode, args.rug_rates, args.unseen_mode, args.bootstrap, args.seed, args.scratch,
            args.run_id) == (20, "entry", "0.005,0.02,0.05", "surcharge", 10000, None, None, None)


def test_the_choices_are_closed():
    parser = build_parser()
    base = ["memecoin", "evaluate", "--backup", "b", "--from", "x", "--to", "y", "--out", "o"]
    for extra in (["--rug-mode", "maybe"], ["--unseen-mode", "half"]):
        with pytest.raises(SystemExit) as stop:
            parser.parse_args([*base, *extra])
        assert stop.value.code == 2


# ------------------------------------------------------------------------------------------------------ a good run

def test_a_run_prints_the_path_of_the_report_and_its_hash_and_no_verdict(feed_world, tmp_path, capsys):
    assert evaluate(feed_world, tmp_path / "out") in (None, 0)
    shown = capsys.readouterr().out
    payload = json.loads(shown)
    assert set(payload) == {"report", "report_sha256"}
    report = Path(payload["report"])
    assert report == tmp_path / "out" / "edge_report.json" and report.exists()
    assert payload["report_sha256"] == report_hash_of_file(report)
    assert not any(word in shown for word in VERDICT_WORDS)                          # the report decides, not the command
    assert json.loads(report.read_text())["verdict"]["prior"] == "insufficient"       # and it is there


def test_it_writes_only_into_out_and_the_scratch_directory(feed_world, tmp_path):
    folder = feed_world.backup.parent
    before_input, before_tmp = only_files(folder), only_files(tmp_path)
    original = feed_world.backup.read_bytes()
    assert evaluate(feed_world, tmp_path / "out", "--scratch", str(tmp_path / "work")) in (None, 0)
    assert only_files(folder) == before_input and feed_world.backup.read_bytes() == original
    created = only_files(tmp_path) - before_tmp
    assert created and all(name.startswith(("out/", "work/")) for name in created)


def test_the_scratch_defaults_to_a_folder_inside_out(feed_world, tmp_path):
    before = only_files(tmp_path)
    assert evaluate(feed_world, tmp_path / "out") in (None, 0)
    created = only_files(tmp_path) - before
    assert created and all(name.startswith("out/") for name in created)
    assert {"out/edge_report.json", "out/signals.jsonl"} <= created and any(n.startswith("out/scratch/") for n in created)


def test_running_it_again_gives_the_same_hash(feed_world, tmp_path, capsys):
    evaluate(feed_world, tmp_path / "out")
    first = json.loads(capsys.readouterr().out)["report_sha256"]
    evaluate(feed_world, tmp_path / "out")
    assert json.loads(capsys.readouterr().out)["report_sha256"] == first


def test_the_other_modes_run(feed_world, tmp_path, capsys):
    assert evaluate(feed_world, tmp_path / "pool", "--rug-mode", "pool") in (None, 0)
    assert evaluate(feed_world, tmp_path / "loss", "--unseen-mode", "total_loss", "--rug-rates", "0.1,0.5") in (None, 0)
    assert capsys.readouterr().out.count("report_sha256") == 2
    document = json.loads((tmp_path / "loss" / "edge_report.json").read_text())
    assert document["meta"]["options"]["rug_rates"] == ["0.005", "0.02", "0.05", "0.1", "0.5"]
    assert evaluate(feed_world, tmp_path / "spelled", "--rug-rates", "0.050,0.10,0.5") in (None, 0)
    spelled = json.loads((tmp_path / "spelled" / "edge_report.json").read_text())
    assert spelled["meta"]["options"]["rug_rates"] == ["0.005", "0.02", "0.05", "0.1", "0.5"]
    assert document["meta"]["options"]["unseen_mode"] == "total_loss"
    assert json.loads((tmp_path / "pool" / "edge_report.json").read_text())["meta"]["options"]["rug_mode"] == "pool"


def test_the_seed_can_come_from_the_configuration(feed_world, tmp_path):
    config = config_file(tmp_path, f"[memecoin]\nv2_null_seed = {SEED}\n")
    assert evaluate(feed_world, tmp_path / "out", config=config, seed=False) in (None, 0)
    assert json.loads((tmp_path / "out" / "edge_report.json").read_text())["meta"]["options"]["seed"] == SEED


def test_the_same_seed_in_the_option_and_the_configuration_runs(feed_world, tmp_path):
    config = config_file(tmp_path, f"[memecoin]\nv2_null_seed = {SEED}\n")
    assert evaluate(feed_world, tmp_path / "out", config=config) in (None, 0)
    assert json.loads((tmp_path / "out" / "edge_report.json").read_text())["meta"]["options"]["seed"] == SEED


# -------------------------------------------------------------------------------------------------- usage errors (2)

def usage_error(capsys, call, text):
    with pytest.raises(SystemExit) as stop:
        call()
    assert stop.value.code == 2 and text in capsys.readouterr().err


def test_without_a_seed_anywhere_it_is_a_usage_error(feed_world, tmp_path, capsys):
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "out", seed=False), "seed")
    assert not (tmp_path / "out").exists()


def test_a_seed_option_that_contradicts_the_configuration_is_a_usage_error(feed_world, tmp_path, capsys):
    config = config_file(tmp_path, f"[memecoin]\nv2_null_seed = {SEED + 1}\n")
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "out", config=config), "v2_null_seed")
    assert not (tmp_path / "out").exists()                                           # a different seed is not evidence


def test_an_unknown_run_is_a_usage_error(feed_world, tmp_path, capsys):
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "out", "--run-id", "nope", run_id=False), "nope")


def test_a_run_id_on_a_backup_without_operator_tables_is_a_usage_error(feed_world, tmp_path, capsys):
    (tmp_path / "w").mkdir()
    copy = without_operator_tables(feed_world, tmp_path / "w")
    old = feed_world.__class__(copy, feed_world.start, feed_world.end, feed_world.settings, feed_world.run_id)
    usage_error(capsys, lambda: evaluate(old, tmp_path / "out"), feed_world.run_id)
    assert not (tmp_path / "out" / "edge_report.json").exists()


def test_a_missing_backup_a_live_one_and_bad_values_are_usage_errors(feed_world, tmp_path, capsys):
    gone = feed_world.__class__(tmp_path / "gone.backup", feed_world.start, feed_world.end, feed_world.settings, None)
    usage_error(capsys, lambda: evaluate(gone, tmp_path / "o1", run_id=False), "gone.backup")
    live = tmp_path / "live.backup"
    shutil.copyfile(feed_world.backup, live)
    (tmp_path / "live.backup-wal").write_bytes(b"x" * 16)
    usage_error(capsys, lambda: evaluate(feed_world.__class__(live, feed_world.start, feed_world.end, feed_world.settings,
                                                              None), tmp_path / "o2", run_id=False), "live")
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o3", "--rug-rates", "0.02,abc"), "--rug-rates")
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o3", "--rug-rates", "1.5"), "--rug-rates")
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o3", "--rug-rates", "NaN"), "--rug-rates")
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o3", "--k", "9"), "--k")      # no pair could be valid
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o3", "--bootstrap", "1"), "--bootstrap")
    assert not any((tmp_path / name).exists() for name in ("o1", "o2", "o3"))


def test_instants_need_a_timezone_and_an_order(feed_world, tmp_path, capsys):
    argv = ["memecoin", "evaluate", "--backup", str(feed_world.backup), "--out", str(tmp_path / "out"), "--seed", "1"]
    usage_error(capsys, lambda: main([*argv, "--from", "2026-10-10T00:00:00", "--to", "2026-10-11T00:00:00Z"]), "--from")
    usage_error(capsys, lambda: main([*argv, "--from", "2026-10-11T00:00:00Z", "--to", "2026-10-10T00:00:00Z"]),
                "--to must not be earlier")


def test_a_latency_the_evaluator_cannot_replicate_is_a_usage_error(feed_world, tmp_path, capsys):
    config = config_file(tmp_path, "[memecoin]\nlatency_seconds = 300\n")
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "out", config=config), "latency_seconds")


def test_an_internal_value_error_is_not_dressed_up_as_a_usage_error(feed_world, tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("internal inconsistency")

    monkeypatch.setattr(run_module, "evaluate_inputs", boom)
    with pytest.raises(ValueError, match="internal inconsistency"):
        evaluate(feed_world, tmp_path / "out")


# ------------------------------------------------------------------------------------------------ failures (exit 1)

def test_an_inexact_conciliation_exits_1_after_writing_the_report(tmp_path, capsys):
    (tmp_path / "w").mkdir()
    world = build_world(tmp_path / "w", forget="dip_reversion")
    with pytest.raises(SystemExit) as stop:
        evaluate(world, tmp_path / "out")
    assert stop.value.code == 1
    report = tmp_path / "out" / "edge_report.json"
    document = json.loads(report.read_text())
    assert report.exists() and document["reconciliation"]["exact"] is False
    assert document["verdict"]["reconciled"] is False and document["verdict"]["prior"] == "unreconciled"
    assert json.loads(capsys.readouterr().out)["report_sha256"] == report_hash_of_file(report)


def test_an_original_that_changes_during_the_run_exits_1_and_writes_no_report(feed_world, tmp_path, monkeypatch, capsys):
    mine = tmp_path / "mine.backup"
    shutil.copyfile(feed_world.backup, mine)
    real = run_module.evaluate_inputs

    def touch_then_evaluate(*args, **kwargs):
        with mine.open("ab") as handle:
            handle.write(b"\0")
        return real(*args, **kwargs)

    monkeypatch.setattr(run_module, "evaluate_inputs", touch_then_evaluate)
    changed = feed_world.__class__(mine, feed_world.start, feed_world.end, feed_world.settings, feed_world.run_id)
    with pytest.raises(SystemExit) as stop:
        evaluate(changed, tmp_path / "out")
    assert stop.value.code == 1 and "changed" in capsys.readouterr().err
    assert not (tmp_path / "out" / "edge_report.json").exists()
