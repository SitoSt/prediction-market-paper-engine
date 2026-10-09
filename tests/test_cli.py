import pytest

from prediction_engine.cli import build_parser, main


@pytest.mark.parametrize(
    "args, expected",
    [
        (["replay", "--from", "2026-01-01", "--to", "2026-01-02", "--speed", "2"], "replay service is not implemented"),
        (["report", "--run-id", "abc"], "report service is not implemented"),
    ],
)
def test_unimplemented_commands_fail_clearly(args, expected, capsys):
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2
    assert expected in capsys.readouterr().err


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
