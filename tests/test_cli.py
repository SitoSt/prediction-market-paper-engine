import asyncio
import json

import pytest

from prediction_engine.cli import build_parser, main
from prediction_engine.storage.database import Database


def test_report_reads_a_recorded_run_and_replay_run(tmp_path, capsys):
    from test_service import (
        ScriptedConnection,
        build_service,
        crossing_messages,
        run_service,
    )

    run_id = asyncio.run(run_service(build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])))

    main(["report", "--run-id", run_id, "--data-dir", str(tmp_path)])
    recorded = json.loads(capsys.readouterr().out)
    assert recorded["run_id"] == run_id
    assert recorded["execution"]["fills"] > 0
    assert recorded["caveats"], "a tiny sample must be caveated"

    # Zero latency, as in the recording: with a real-clock recording a latency-delayed intent never sees a later event.
    config_path = tmp_path / "zero-latency.toml"
    config_path.write_text('[app]\nmode = "paper"\nassets = ["BTC"]\nlatency_ms = 0\n')
    main(["replay", "--from", "2000-01-01T00:00:00Z", "--to", "2100-01-01T00:00:00Z",
          "--config", str(config_path), "--data-dir", str(tmp_path), "--run-id", "replay-r"])
    capsys.readouterr()
    main(["report", "--run-id", "replay-r", "--data-dir", str(tmp_path)])
    replayed = json.loads(capsys.readouterr().out)
    assert replayed["database"].endswith("replay-r.db")
    assert replayed["execution"]["fills"] == recorded["execution"]["fills"]


def test_report_unknown_run(tmp_path, capsys):
    main(["report", "--run-id", "nope", "--data-dir", str(tmp_path)])
    assert "unknown run" in json.loads(capsys.readouterr().out)["error"]


def test_report_sensitivity_requires_a_range(tmp_path, capsys):
    from test_service import (
        ScriptedConnection,
        build_service,
        crossing_messages,
        run_service,
    )

    run_id = asyncio.run(run_service(build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])))
    with pytest.raises(SystemExit) as error:
        main(["report", "--run-id", run_id, "--data-dir", str(tmp_path), "--sensitivity-latency-ms", "100,60000"])
    assert error.value.code == 2
    assert "requires --from and --to" in capsys.readouterr().err

    main(["report", "--run-id", run_id, "--data-dir", str(tmp_path), "--sensitivity-latency-ms", "100,60000",
          "--from", "2000-01-01T00:00:00Z", "--to", "2100-01-01T00:00:00Z"])
    payload = json.loads(capsys.readouterr().out)
    assert [row["latency_ms"] for row in payload["sensitivity"]] == [100, 60000]
    assert payload["sensitivity"][1]["fills"] == 0


def test_replay_rejects_a_timestamp_without_timezone(capsys):
    with pytest.raises(SystemExit) as error:
        main(["replay", "--from", "2026-01-01", "--to", "2026-01-02"])
    assert error.value.code == 2
    assert "must include a timezone" in capsys.readouterr().err


def test_replay_rejects_an_inverted_range(capsys):
    with pytest.raises(SystemExit) as error:
        main(["replay", "--from", "2026-01-02T00:00:00Z", "--to", "2026-01-01T00:00:00Z"])
    assert error.value.code == 2
    assert "must not be earlier" in capsys.readouterr().err


def test_replay_requires_a_recorded_database(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main(["replay", "--from", "2026-01-01T00:00:00Z", "--to", "2026-01-02T00:00:00Z", "--data-dir", str(tmp_path)])
    assert error.value.code == 2
    assert "no paper database" in capsys.readouterr().err


def test_replay_writes_a_separate_run_and_never_overwrites_it(tmp_path, capsys):
    from test_service import (
        ScriptedConnection,
        build_service,
        crossing_messages,
        run_service,
    )

    asyncio.run(run_service(build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])))
    argv = ["replay", "--from", "2000-01-01T00:00:00Z", "--to", "2100-01-01T00:00:00Z", "--data-dir", str(tmp_path)]

    main([*argv, "--run-id", "replay-cli"])

    summary = json.loads(capsys.readouterr().out)
    assert summary["run_id"] == "replay-cli"
    assert summary["status"] == "completed"
    assert summary["database"] == str(tmp_path / "replay-cli.db")
    assert (tmp_path / "replay-cli.db").exists()
    with pytest.raises(SystemExit) as error:
        main([*argv, "--run-id", "replay-cli"])
    assert error.value.code == 2
    assert "already exists" in capsys.readouterr().err


def test_record_parser_accepts_storage_and_resume_options():
    args = build_parser().parse_args(["record", "--config", "config/example.toml", "--data-dir", "/tmp/data", "--resume", "run-1", "--log-level", "DEBUG"])
    assert args.command == "record"
    assert str(args.config) == "config/example.toml"
    assert str(args.data_dir) == "/tmp/data"
    assert args.resume == "run-1"
    assert args.log_level == "DEBUG"


def test_replay_requires_time_range():
    with pytest.raises(SystemExit) as error:
        main(["replay"])
    assert error.value.code == 2


def test_replay_rejects_negative_speed(capsys):
    with pytest.raises(SystemExit) as error:
        main(["replay", "--from", "start", "--to", "end", "--speed", "-1"])
    assert error.value.code == 2
    assert "must be non-negative" in capsys.readouterr().err


def test_status_parser_accepts_run_and_storage_options():
    args = build_parser().parse_args(["status", "--data-dir", "/tmp/data", "--run-id", "run-1"])
    assert args.command == "status"
    assert str(args.data_dir) == "/tmp/data"
    assert args.run_id == "run-1"


def test_status_reports_missing_database(tmp_path, capsys):
    main(["status", "--data-dir", str(tmp_path)])
    assert "no paper database" in json.loads(capsys.readouterr().out)["error"]


def test_record_config_load_error_exits_clearly(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main(["record", "--config", str(tmp_path / "missing.toml")])
    assert error.value.code == 2
    assert "Invalid configuration" in capsys.readouterr().err


def test_run_record_applies_data_dir_override(tmp_path, monkeypatch):
    captured = {}

    class StubService:
        def __init__(self, config, **kwargs):
            captured["config"] = config

        async def run(self, resume_run_id=None, stop_event=None):
            captured["resume_run_id"] = resume_run_id
            return "run-stub"

    class NoopTransport:
        def __init__(self, *args, **kwargs):
            pass

        async def aclose(self):
            pass

    monkeypatch.setattr("prediction_engine.cli.RecordService", StubService)
    monkeypatch.setattr("prediction_engine.cli.WebsocketsTransport", NoopTransport)
    monkeypatch.setattr("prediction_engine.cli.HttpxTransport", NoopTransport)

    main(["record", "--data-dir", str(tmp_path), "--log-level", "ERROR"])

    assert captured["config"].data_dir == tmp_path
    assert captured["resume_run_id"] is None


def test_status_summarizes_the_latest_run(tmp_path, capsys):
    database = Database.open(tmp_path / "paper.db")
    database.connection.execute(
        """INSERT INTO runs(run_id, strategy, strategy_version, started_at, ended_at, bankroll, status, metrics_json, stop_reason, created_at)
           VALUES ('run-1', 'paper-record', '1', '2026-01-01T00:00:00Z', '2026-01-01T01:00:00Z', '50', 'stopped', '{}', 'market_feed_ended', '2026-01-01T00:00:00Z')"""
    )
    database.connection.execute(
        """INSERT INTO positions(run_id, market_id, token_id, outcome, quantity, cost_basis, updated_at)
           VALUES ('run-1', 'm1', 't1', 'Yes', '1', '0.5', '2026-01-01T00:00:00Z')"""
    )
    database.connection.execute(
        """INSERT INTO raw_events(event_type, raw_payload_json, provider_timestamp, received_timestamp, source, schema_version, inserted_at, dedupe_key)
           VALUES ('book', '{}', '2026-01-01T00:30:00Z', '2026-01-01T00:30:00Z', 's', '1', '2026-01-01T00:30:00Z', 'k')"""
    )
    database.close()

    main(["status", "--data-dir", str(tmp_path)])

    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == "run-1"
    assert payload["status"] == "stopped"
    assert payload["stop_reason"] == "market_feed_ended"
    assert payload["open_positions"] == 1
    assert payload["fills"] == 0
    assert payload["last_event_at"] == "2026-01-01T00:30:00Z"
