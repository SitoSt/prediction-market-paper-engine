import json
from pathlib import Path

import pytest
from memecoin_helpers import raw_item
from web_helpers import make_database

from prediction_engine.cli import build_parser
from prediction_engine.web.cli import build_sources, exposure_warning
from prediction_engine.web.deltas import DatabaseSource
from prediction_engine.web.demo import ReplaySource


def parse(*argv):
    parser = build_parser()
    return parser, parser.parse_args(["web", *argv])


def test_web_command_defaults_to_loopback_and_live_data():
    _, args = parse()
    assert args.host == "127.0.0.1" and args.port == 8765 and args.demo is None and args.allow_origin == []


def test_demo_flag_means_replay_unless_synthetic_is_given():
    assert parse("--demo")[1].demo == "replay"
    assert parse("--demo", "synthetic")[1].demo == "synthetic"
    assert parse("--allow-origin", "http://a:1", "--allow-origin", "http://b:2")[1].allow_origin == ["http://a:1", "http://b:2"]


def test_live_mode_watches_both_databases_even_if_they_do_not_exist_yet(tmp_path):
    parser, args = parse()
    sources, mode = build_sources(parser, args, tmp_path)
    assert mode == "live" and [type(s) for s in sources] == [DatabaseSource, DatabaseSource]
    assert [s.status()["file"] for s in sources] == ["paper.db", "memecoin.db"]
    assert all("path" not in s.status() and str(tmp_path) not in str(s.status()) for s in sources)  # no absolute path leaves the server


def test_synthetic_demo_needs_no_files(tmp_path):
    parser, args = parse("--demo", "synthetic")
    sources, mode = build_sources(parser, args, tmp_path)
    assert mode == "synthetic" and isinstance(sources[0], ReplaySource)
    assert list(tmp_path.iterdir()) == []


def test_replay_demo_reads_recorded_snapshots_and_creates_no_files(tmp_path):
    database = make_database(tmp_path, "memecoin.db")
    database.connection.execute(
        "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) "
        "VALUES ('solana', 'pool-1', 'geckoterminal', '2026-10-11T10:00:00+00:00', ?)",
        (json.dumps(raw_item("pool-1")),),
    )
    database.close()
    before = sorted(p.name for p in tmp_path.iterdir())
    parser, args = parse("--demo")
    sources, mode = build_sources(parser, args, tmp_path)
    assert mode == "demo" and isinstance(sources[0], ReplaySource) and sources[0].status()["messages"] == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_replay_demo_without_recorded_data_exits_with_a_clear_error(tmp_path, capsys):
    parser, args = parse("--demo")
    with pytest.raises(SystemExit):
        build_sources(parser, args, tmp_path)
    assert "--demo synthetic" in capsys.readouterr().err
    assert not Path(tmp_path / "memecoin.db").exists()


def test_non_positive_speed_is_rejected(tmp_path):
    parser, args = parse("--demo", "synthetic", "--speed", "0")
    with pytest.raises(SystemExit):
        build_sources(parser, args, tmp_path)


def test_exposing_the_server_beyond_loopback_warns():
    assert exposure_warning("127.0.0.1") is None and exposure_warning("localhost") is None
    assert "no authentication" in exposure_warning("0.0.0.0")


def test_packaged_page_exists():
    from prediction_engine.web.server import STATIC_DIR

    assert (STATIC_DIR / "index.html").is_file()


@pytest.mark.parametrize("flag,value", [
    ("--speed", "nan"), ("--speed", "inf"), ("--speed", "0"), ("--speed", "-1"),
    ("--poll-interval", "0"), ("--poll-interval", "-1"), ("--poll-interval", "nan"), ("--poll-interval", "inf"),
    ("--port", "0"), ("--port", "65536"), ("--port", "-5"),
])
def test_invalid_numeric_flags_are_parser_errors(tmp_path, flag, value):
    parser, args = parse(flag, value)
    with pytest.raises(SystemExit):
        build_sources(parser, args, tmp_path)


def test_valid_numeric_flags_are_accepted(tmp_path):
    parser, args = parse("--speed", "2.5", "--poll-interval", "0.1", "--port", "65535")
    build_sources(parser, args, tmp_path)
