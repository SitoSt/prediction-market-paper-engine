"""`prediction-engine memecoin evaluate`: its two stages, the frozen options, usage errors, exit codes and outputs."""

import json
import shutil
from datetime import timedelta

import pytest
from edge_run_helpers import SEED, build_world, only_files, without_operator_tables

from prediction_engine.cli import build_parser, main
from prediction_engine.memecoin.edge import report as report_module
from prediction_engine.memecoin.edge import run as run_module
from prediction_engine.memecoin.edge.report import report_hash_of_file

OPTIONS = {"--stage", "--backup", "--from", "--to", "--run-id", "--check", "--scratch", "--out"}
VERDICT_WORDS = ("no_go", "insufficient", "inconclusive", '"go"', "verdict")


def iso(moment):
    return moment.isoformat().replace("+00:00", "Z")


@pytest.fixture(autouse=True)
def clean_commit(monkeypatch):
    """The commit is the one of a clean checkout, whatever the state of the working tree running the tests."""
    monkeypatch.setattr(run_module, "code_commit", lambda: "c" * 40)


@pytest.fixture
def due(monkeypatch):
    """The small world is four days long: pretend the last week is already here so its check orders the opening."""
    monkeypatch.setattr(report_module, "MAX_WEEKS", 0)


@pytest.fixture
def config(tmp_path):
    return config_file(tmp_path, f"[memecoin]\nv2_null_seed = {SEED}\nuniverse_min_holders = 1000\n")


def evaluate(world, out, config, *extra, stage="check"):
    return main(["memecoin", "evaluate", "--stage", stage, "--backup", str(world.backup), "--from", iso(world.start),
                 "--to", iso(world.end), "--run-id", world.run_id or "none", "--out", str(out), "--config", str(config),
                 "--data-dir", str(config.parent / "data"), *extra])


def config_file(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


# ------------------------------------------------------------------------------------------------------- the parser

def subparser(name):
    """The argparse parser of `memecoin <name>` (argparse has no public way to get it)."""
    top = build_parser()._subparsers._group_actions[0].choices["memecoin"]
    return top._subparsers._group_actions[0].choices[name]


def test_the_command_has_no_option_that_could_change_the_result():
    options = {s for action in subparser("evaluate")._actions for s in action.option_strings} - {"-h", "--help"}
    assert options == OPTIONS | {"--config", "--data-dir"}                      # the last two come from `common`


@pytest.mark.parametrize("missing", ["--stage", "--backup", "--from", "--to", "--run-id", "--out"])
def test_the_stage_the_run_and_the_range_are_required(missing, capsys):
    given = {"--stage": "check", "--backup": "b", "--from": "x", "--to": "y", "--run-id": "r", "--out": "o"}
    del given[missing]
    with pytest.raises(SystemExit) as stop:
        build_parser().parse_args(["memecoin", "evaluate", *(text for pair in given.items() for text in pair)])
    assert stop.value.code == 2 and missing in capsys.readouterr().err


# ------------------------------------------------------------------------------------------------- the two stages

def test_the_check_writes_the_blind_review_and_no_report(feed_world, tmp_path, config, capsys):
    folder = feed_world.backup.parent
    before_input, original = only_files(folder), feed_world.backup.read_bytes()
    assert evaluate(feed_world, tmp_path / "out", config) in (None, 0)
    shown = json.loads(capsys.readouterr().out)
    assert set(shown) == {"check", "check_sha256", "open_now"} and shown["open_now"] is False
    created = only_files(tmp_path / "out")
    assert {name for name in created if not name.startswith("scratch/")} == {"blind_check.json", "shadow_returns.json"}
    assert only_files(folder) == before_input and feed_world.backup.read_bytes() == original
    document = json.loads((tmp_path / "out" / "blind_check.json").read_text())
    assert document["reconciliation"]["exact"] is True and document["strategies"]["breakout_24h"]["counts"]["signals"] == 1


def test_the_opening_writes_the_report_once_and_prints_no_verdict(feed_world, tmp_path, config, due, capsys):
    evaluate(feed_world, tmp_path / "check", config)
    assert json.loads(capsys.readouterr().out)["open_now"] is True
    order = ("--check", str(tmp_path / "check" / "blind_check.json"))
    assert evaluate(feed_world, tmp_path / "open", config, *order, "--scratch", str(tmp_path / "work"), stage="open") in (None, 0)
    shown = capsys.readouterr().out
    report = tmp_path / "open" / "edge_report.json"
    assert json.loads(shown) == {"report": str(report), "report_sha256": report_hash_of_file(report)}
    assert not any(word in shown for word in VERDICT_WORDS)                          # the report decides, not the command
    document = json.loads(report.read_text())
    check = json.loads((tmp_path / "check" / "blind_check.json").read_text())
    assert document["verdict"]["overall"] == "insufficient" and document["meta"]["check_sha256"] == check["check_sha256"]
    assert document["meta"]["options"]["bootstrap"] == 10000 and document["meta"]["options"]["seed"] == SEED
    assert only_files(tmp_path / "open") == {"edge_report.json", "signals.jsonl"}
    before = report.read_bytes()
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "again", config, *order, stage="open"), "already opened")
    evaluate(feed_world, tmp_path / "recheck", config)                                # another check does not reopen it either
    again = ("--check", str(tmp_path / "recheck" / "blind_check.json"))
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "again", config, *again, stage="open"), "already opened")
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "open", config, *order, stage="open"), "already exists")
    assert report.read_bytes() == before and not (tmp_path / "again" / "edge_report.json").exists()


def test_a_check_that_does_not_order_it_opens_nothing(feed_world, tmp_path, config, capsys):
    evaluate(feed_world, tmp_path / "check", config)
    order = ("--check", str(tmp_path / "check" / "blind_check.json"))
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "open", config, *order, stage="open"), "keep collecting")
    assert not (tmp_path / "open").exists()


def test_the_opening_refuses_another_range_or_another_code(feed_world, tmp_path, config, due, monkeypatch, capsys):
    evaluate(feed_world, tmp_path / "check", config)
    order = ("--check", str(tmp_path / "check" / "blind_check.json"))
    shorter = feed_world.__class__(feed_world.backup, feed_world.start, feed_world.end - timedelta(hours=1),
                                   feed_world.settings, feed_world.run_id)
    usage_error(capsys, lambda: evaluate(shorter, tmp_path / "o1", config, *order, stage="open"), "differs from the check in")
    monkeypatch.setattr(run_module, "code_commit", lambda: "d" * 40)
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o2", config, *order, stage="open"), "code_commit")
    for commit in ("c" * 40 + "-dirty", None):
        monkeypatch.setattr(run_module, "code_commit", lambda commit=commit: commit)
        usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o3", config, *order, stage="open"), "exact commit")
    assert not (tmp_path / "data" / "evaluation-v2-opened.json").exists()              # a refused opening is not an opening
    assert not any((tmp_path / name / "edge_report.json").exists() for name in ("o1", "o2", "o3"))


def test_the_check_option_belongs_to_the_opening(feed_world, tmp_path, config, capsys):
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o", config, stage="open"), "--check")
    usage_error(capsys, lambda: evaluate(feed_world, tmp_path / "o", config, "--check", "x"), "--check")


# -------------------------------------------------------------------------------------------------- usage errors (2)

def usage_error(capsys, call, text):
    with pytest.raises(SystemExit) as stop:
        call()
    assert stop.value.code == 2 and text in capsys.readouterr().err


def test_a_configuration_that_is_not_the_preregistered_one_is_a_usage_error(feed_world, tmp_path, capsys):
    for text, name in (("", "v2_null_seed"), (f"v2_null_seed = {SEED + 1}\n", "v2_null_seed"),
                       (f"v2_null_seed = {SEED}\noperator_rug_rate = 0.01\n", "operator_rug_rate"),
                       (f"v2_null_seed = {SEED}\nlatency_seconds = 300\n", "latency_seconds")):
        other = config_file(tmp_path, "[memecoin]\n" + text)
        usage_error(capsys, lambda other=other: evaluate(feed_world, tmp_path / "out", other), name)
    assert not (tmp_path / "out").exists()


def test_an_unknown_run_or_a_backup_without_operator_tables_is_a_usage_error(feed_world, tmp_path, config, capsys):
    unknown = feed_world.__class__(feed_world.backup, feed_world.start, feed_world.end, feed_world.settings, "nope")
    usage_error(capsys, lambda: evaluate(unknown, tmp_path / "out", config), "nope")
    (tmp_path / "w").mkdir()
    copy = without_operator_tables(feed_world, tmp_path / "w")
    old = feed_world.__class__(copy, feed_world.start, feed_world.end, feed_world.settings, feed_world.run_id)
    usage_error(capsys, lambda: evaluate(old, tmp_path / "out", config), feed_world.run_id)
    assert not (tmp_path / "out" / "blind_check.json").exists()


def test_a_missing_backup_and_a_live_one_are_usage_errors(feed_world, tmp_path, config, capsys):
    def world_at(path):
        return feed_world.__class__(path, feed_world.start, feed_world.end, feed_world.settings, feed_world.run_id)

    usage_error(capsys, lambda: evaluate(world_at(tmp_path / "gone.backup"), tmp_path / "o1", config), "gone.backup")
    live = tmp_path / "live.backup"
    shutil.copyfile(feed_world.backup, live)
    (tmp_path / "live.backup-wal").write_bytes(b"x" * 16)
    usage_error(capsys, lambda: evaluate(world_at(live), tmp_path / "o2", config), "live")
    assert not any((tmp_path / name).exists() for name in ("o1", "o2"))


def test_instants_need_a_timezone_an_order_and_at_most_26_weeks(feed_world, tmp_path, config, capsys):
    argv = ["memecoin", "evaluate", "--stage", "check", "--backup", str(feed_world.backup), "--out", str(tmp_path / "out"),
            "--run-id", "r", "--config", str(config)]
    for start, end, text in (("2026-10-10T00:00:00", "2026-10-11T00:00:00Z", "--from"),
                             ("2026-10-11T00:00:00Z", "2026-10-10T00:00:00Z", "--to must not be earlier"),
                             ("2026-01-01T00:00:00Z", "2026-07-02T00:00:01Z", "2026-07-02T00:00:00+00:00"),
                             ("2099-01-01T00:00:00Z", "2099-01-02T00:00:00Z", "in the future")):
        usage_error(capsys, lambda start=start, end=end: main([*argv, "--from", start, "--to", end]), text)


def test_an_internal_value_error_is_not_dressed_up_as_a_usage_error(feed_world, tmp_path, config, monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("internal inconsistency")

    monkeypatch.setattr(run_module, "evaluate_inputs", boom)
    with pytest.raises(ValueError, match="internal inconsistency"):
        evaluate(feed_world, tmp_path / "out", config)


# ------------------------------------------------------------------------------------------------ failures (exit 1)

def test_an_inexact_conciliation_exits_1_after_writing_the_check(tmp_path, config, capsys):
    (tmp_path / "w").mkdir()
    world = build_world(tmp_path / "w", forget="dip_reversion")
    with pytest.raises(SystemExit) as stop:
        evaluate(world, tmp_path / "out", config)
    assert stop.value.code == 1 and json.loads(capsys.readouterr().out)["open_now"] is False
    assert json.loads((tmp_path / "out" / "blind_check.json").read_text())["reconciliation"]["exact"] is False


def test_an_original_that_changes_during_the_run_exits_1_and_writes_nothing(feed_world, tmp_path, config, monkeypatch, capsys):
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
        evaluate(changed, tmp_path / "out", config)
    assert stop.value.code == 1 and "changed" in capsys.readouterr().err
    assert not (tmp_path / "out" / "blind_check.json").exists()
