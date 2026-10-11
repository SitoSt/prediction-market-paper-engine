from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, raw_item

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.replay import (
    load_snapshots,
    run_in_memory,
    run_replay,
    settings_fingerprint,
)
from prediction_engine.memecoin.storage import SnapshotRepository, TradeRepository
from prediction_engine.storage import Database

START = NOW - timedelta(hours=1)
END = NOW + timedelta(hours=1)


def settings(**overrides):
    fields = {"latency_seconds": 5, "rug_rate": 0, "max_slippage": 0.5}
    fields.update(overrides)
    return MemecoinSettings(**fields)


@pytest.fixture
def source(tmp_path):
    database = Database.open(tmp_path / "memecoin.db")
    repo = SnapshotRepository(database)
    # momentum scenario: eligible, buy pressure, then a doubling price
    for seconds, price in [(0, "0.01"), (10, "0.01"), (30, "0.02"), (60, "0.02"), (90, "0.02")]:
        repo.append("solana", "pool-1", "geckoterminal", NOW + timedelta(seconds=seconds), raw_item("pool-1", price=price))
    yield database
    database.close()


def test_load_snapshots_skips_malformed_rows_and_keeps_order(source):
    bad = raw_item("pool-2")
    bad["attributes"]["base_token_price_usd"] = "0"
    SnapshotRepository(source).append("solana", "pool-2", "geckoterminal", NOW + timedelta(seconds=15), bad)
    snapshots = list(load_snapshots(source, START, END))
    assert [s.pool_address for s in snapshots] == ["pool-1"] * 5
    assert [s.received_timestamp for s in snapshots] == sorted(s.received_timestamp for s in snapshots)


def test_replay_runs_the_strategy_and_writes_a_separate_database(tmp_path, source):
    result = run_replay(settings(), "new_pool_momentum", source, START, END, target_path=tmp_path / "r.db", run_id="meme-r1")

    assert result.run_id == "meme-r1" and result.snapshots == 5 and result.skipped == 0 and result.warnings == []
    target = Database.open_readonly(tmp_path / "r.db")
    run = target.connection.execute("SELECT * FROM runs WHERE run_id = 'meme-r1'").fetchone()
    assert run["status"] == "completed" and run["stop_reason"] == "replay_complete"
    assert run["strategy"] == "meme:new_pool_momentum"
    trades = TradeRepository(target).list("meme-r1")
    target.connection.close()
    filled = [t for t in trades if t.status == "filled"]
    assert [t.side for t in filled] == ["buy", "sell"]
    pnl = sum(t.cash_effect for t in filled)
    # buy 10.00 + 0.05 network fee; sell about 19.74 - 0.05 (hand calculation in the plan: about +9.64)
    assert Decimal("9.5") < pnl < Decimal("9.8")


def test_replay_never_mutates_the_source(tmp_path, source):
    before = source.connection.execute("SELECT COUNT(*) FROM meme_snapshots").fetchone()[0]
    run_replay(settings(), "new_pool_momentum", source, START, END, target_path=tmp_path / "r.db", run_id="x")
    assert source.connection.execute("SELECT COUNT(*) FROM meme_snapshots").fetchone()[0] == before
    assert source.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_replay_refuses_to_overwrite_an_existing_database(tmp_path, source):
    run_replay(settings(), "no_trade", source, START, END, target_path=tmp_path / "r.db", run_id="x")
    with pytest.raises(FileExistsError):
        run_replay(settings(), "no_trade", source, START, END, target_path=tmp_path / "r.db", run_id="y")


def test_identical_input_and_settings_replay_identically(tmp_path, source):
    first = run_in_memory(settings(), "new_pool_momentum", source, START, END)
    second = run_in_memory(settings(), "new_pool_momentum", source, START, END)
    assert first == second and first


def test_changed_latency_costs_or_changes_the_result(tmp_path, source):
    fast = run_in_memory(settings(latency_seconds=0), "new_pool_momentum", source, START, END)
    slow = run_in_memory(settings(latency_seconds=45), "new_pool_momentum", source, START, END)
    assert [t.executed_at for t in fast] != [t.executed_at for t in slow]


def test_unknown_strategy_fails_before_creating_files(tmp_path, source):
    with pytest.raises(ValueError, match="unknown meme coin strategy"):
        run_replay(settings(), "moon", source, START, END, target_path=tmp_path / "r.db", run_id="x")
    assert not (tmp_path / "r.db").exists()


def test_empty_range_completes_with_a_warning(tmp_path, source):
    result = run_replay(settings(), "new_pool_momentum", source, NOW + timedelta(days=5), NOW + timedelta(days=6),
                        target_path=tmp_path / "r.db", run_id="empty")
    assert result.snapshots == 0 and result.warnings and "no snapshots" in result.warnings[0]


def test_malformed_rows_are_counted_as_skipped(tmp_path, source):
    bad = raw_item("pool-2")
    bad["attributes"].pop("address")
    SnapshotRepository(source).append("solana", "pool-2", "geckoterminal", NOW + timedelta(seconds=15), bad)
    result = run_replay(settings(), "no_trade", source, START, END, target_path=tmp_path / "r.db", run_id="x")
    assert result.snapshots == 5 and result.skipped == 1


def test_failed_replay_marks_the_run_failed_and_releases_the_file(tmp_path, source, monkeypatch):
    from prediction_engine.memecoin import replay as replay_module

    def boom(self, snapshot):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(replay_module.MemeEngine, "process", boom)
    with pytest.raises(RuntimeError):
        run_replay(settings(), "new_pool_momentum", source, START, END, target_path=tmp_path / "r.db", run_id="bad")
    target = Database.open_readonly(tmp_path / "r.db")
    run = target.connection.execute("SELECT status, stop_reason FROM runs WHERE run_id = 'bad'").fetchone()
    target.connection.close()
    assert (run["status"], run["stop_reason"]) == ("failed", "RuntimeError")


def test_corrupt_stored_rows_are_skipped_and_counted_not_fatal(tmp_path, source):
    source.connection.execute(
        "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) VALUES (?, ?, ?, ?, ?)",
        ("solana", "broken", "geckoterminal", (NOW + timedelta(seconds=15)).isoformat(), "{not json"),
    )
    source.connection.execute(
        "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) VALUES (?, ?, ?, ?, ?)",
        ("solana", "broken2", "geckoterminal", "2026-10-09T12:00:20+00:00", "[]"),
    )
    assert len(list(load_snapshots(source, START, END))) == 5
    result = run_replay(settings(), "no_trade", source, START, END, target_path=tmp_path / "r.db", run_id="corrupt")
    assert result.snapshots == 5 and result.skipped >= 1
    assert any("corrupt" in warning for warning in result.warnings)


def test_the_fingerprint_does_not_depend_on_the_api_keys():
    bare = settings()
    keyed = settings(jupiter_api_key="jup-secret", coingecko_demo_api_key="cg-secret")
    assert settings_fingerprint(bare) == settings_fingerprint(keyed)
    assert settings_fingerprint(bare) != settings_fingerprint(settings(latency_seconds=6))     # real settings still count
