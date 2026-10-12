"""`memecoin operate`, `operate-replay` and `operator-status` (no network: the three HTTP clients are faked)."""

import json
import signal
import sqlite3

import pytest
from test_feed_cli import (  # noqa: F401 - pytest fixture, requested by name
    FakeHttp,
    common,
    fakes,
)

from prediction_engine.cli import build_parser, main
from prediction_engine.memecoin import cli as meme_cli
from prediction_engine.memecoin.operator import OperatorFault
from prediction_engine.memecoin.operator_storage import OperatorStore, ReplayDivergence
from prediction_engine.storage import Database

STRATEGIES = ["breakout_24h", "dip_reversion", "no_trade", "random_eligible_v2"]


def seeded(tmp_path):
    config = tmp_path / "seeded.toml"
    config.write_text("[memecoin]\nv2_null_seed = 7\n")
    return ["--config", str(config)]


@pytest.fixture
def interrupt_on_jupiter(monkeypatch, request):
    """Deliver SIGINT (through the loop's own handler, no real signal) on the first Jupiter or DexScreener call."""
    import asyncio

    handlers = {}
    probe = asyncio.new_event_loop()
    loop_class = type(probe)
    probe.close()
    original = loop_class.add_signal_handler

    def record(self, number, callback, *args):
        handlers[number] = (callback, args)
        return original(self, number, callback, *args)

    monkeypatch.setattr(loop_class, "add_signal_handler", record)

    def deliver():
        callback, args = handlers[signal.SIGINT]
        callback(*args)

    created = request.getfixturevalue("fakes")
    created["overrides"]["jupiter"] = FakeHttp("jupiter", on_call=deliver)
    created["overrides"]["dex"] = FakeHttp("dex", on_call=deliver)      # a resumed run already has its photo
    return created


def test_the_parser_knows_the_three_commands(tmp_path):
    parser = build_parser()
    operate = parser.parse_args(["memecoin", "operate", "--resume", "op-1", "--env-file", str(tmp_path / "e")])
    assert operate.memecoin_command == "operate" and operate.resume == "op-1"
    assert parser.parse_args(["memecoin", "operate-replay", "--run-id", "op-1"]).run_id == "op-1"
    assert parser.parse_args(["memecoin", "operator-status"]).run_id is None


@pytest.mark.usefixtures("fakes")
def test_operate_refuses_to_start_without_the_null_seed(tmp_path):
    with pytest.raises(SystemExit) as exit_info:
        main(["memecoin", "operate", *common(tmp_path), "--log-level", "ERROR"])
    assert exit_info.value.code == 2
    assert not (tmp_path / "memecoin.db").exists()


def test_operate_starts_a_run_stops_on_a_signal_and_can_resume_it(tmp_path, capsys, interrupt_on_jupiter):
    main(["memecoin", "operate", *seeded(tmp_path), *common(tmp_path), "--log-level", "ERROR"])
    database = Database.open(tmp_path / "memecoin.db")
    [run_id] = [row[0] for row in database.connection.execute("SELECT run_id FROM operator_runs")]
    run = OperatorStore(database).run(run_id)
    assert (run.status, run.stop_reason, sorted(run.strategies)) == ("stopped", "signal", STRATEGIES)
    assert run.heartbeat_at is not None
    assert run.last_snapshot_id == OperatorStore(database).latest_snapshot_id()     # its rows end here
    database.close()
    main(["memecoin", "operator-status", *seeded(tmp_path), "--data-dir", str(tmp_path)])
    status = json.loads(capsys.readouterr().out)
    assert status["run_id"] == run_id and status["status"] == "stopped"
    assert sorted(p["strategy"] for p in status["portfolios"]) == STRATEGIES
    assert {p["cash_sol"] for p in status["portfolios"]} == {"0.2"} and status["checks"]["no_trade_intact"] is True
    main(["memecoin", "operate", *seeded(tmp_path), *common(tmp_path), "--resume", run_id, "--log-level", "ERROR"])
    database = Database.open(tmp_path / "memecoin.db")
    assert database.connection.execute("SELECT COUNT(*) FROM operator_runs").fetchone()[0] == 1
    database.close()


@pytest.mark.usefixtures("fakes")
def test_resume_of_an_unknown_run_is_a_usage_error(tmp_path):
    with pytest.raises(SystemExit) as exit_info:
        main(["memecoin", "operate", *seeded(tmp_path), *common(tmp_path), "--resume", "nope", "--log-level", "ERROR"])
    assert exit_info.value.code == 2


def test_operate_replay_rebuilds_a_recorded_run_into_a_new_database(tmp_path, capsys, interrupt_on_jupiter):
    main(["memecoin", "operate", *seeded(tmp_path), *common(tmp_path), "--log-level", "ERROR"])
    database = Database.open(tmp_path / "memecoin.db")
    [run_id] = [row[0] for row in database.connection.execute("SELECT run_id FROM operator_runs")]
    database.close()
    main(["memecoin", "operate-replay", *seeded(tmp_path), "--data-dir", str(tmp_path), "--run-id", run_id])
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "replayed" and payload["database"].endswith(f"{run_id}-replay.db")
    with pytest.raises(SystemExit):                     # never overwrites an earlier replay
        main(["memecoin", "operate-replay", *seeded(tmp_path), "--data-dir", str(tmp_path), "--run-id", run_id])


def test_operate_replay_needs_a_run_or_a_full_range(tmp_path):
    with pytest.raises(SystemExit) as exit_info:
        main(["memecoin", "operate-replay", "--data-dir", str(tmp_path), "--from", "2026-10-11T00:00:00+00:00"])
    assert exit_info.value.code == 2


def test_operator_status_of_an_unknown_run_says_so(tmp_path, capsys):
    Database.open(tmp_path / "memecoin.db").close()
    main(["memecoin", "operator-status", "--data-dir", str(tmp_path), "--run-id", "nope"])
    assert json.loads(capsys.readouterr().out) == {"error": "unknown operator run: nope"}


@pytest.mark.usefixtures("fakes")
@pytest.mark.parametrize("fault", [ReplayDivergence("trade op-1-cheap-t1 differs"), OperatorFault("accounting")])
def test_a_resume_that_diverges_from_its_rows_is_a_clean_error(tmp_path, monkeypatch, capsys, fault):
    opened = []
    real_open = Database.open
    monkeypatch.setattr(meme_cli.Database, "open", lambda path: opened.append(real_open(path)) or opened[-1])

    def diverge(*_args, **_kwargs):
        raise fault

    monkeypatch.setattr(meme_cli, "resume_run", diverge)
    with pytest.raises(SystemExit) as exit_info:
        main(["memecoin", "operate", *seeded(tmp_path), *common(tmp_path), "--resume", "op-1", "--log-level", "ERROR"])
    assert exit_info.value.code == 1                                          # not a usage error (2)
    assert str(fault) in capsys.readouterr().err
    with pytest.raises(sqlite3.ProgrammingError):                             # the database was closed
        opened[0].connection.execute("SELECT 1")


@pytest.mark.usefixtures("fakes")
def test_a_heartbeat_that_dies_on_a_storage_error_stops_the_operator(tmp_path, monkeypatch):
    real_heartbeat = OperatorStore.heartbeat

    def heartbeat(self, run_id, at, *, last_event_at=None):
        if last_event_at is None:                                             # only the wall-clock heartbeat task
            raise sqlite3.OperationalError("disk I/O error")
        return real_heartbeat(self, run_id, at, last_event_at=last_event_at)

    def hang(*_args):
        raise TimeoutError("the operator kept running after its heartbeat died")

    monkeypatch.setattr(OperatorStore, "heartbeat", heartbeat)
    previous = signal.signal(signal.SIGALRM, hang)
    signal.alarm(20)
    try:
        with pytest.raises(sqlite3.OperationalError):
            main(["memecoin", "operate", *seeded(tmp_path), *common(tmp_path), "--log-level", "ERROR"])
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    database = Database.open(tmp_path / "memecoin.db")
    [status] = [row[0] for row in database.connection.execute("SELECT status FROM operator_runs")]
    database.close()
    assert status == "failed"
