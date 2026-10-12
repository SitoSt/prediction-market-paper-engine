import json
import sqlite3
from datetime import UTC, datetime, timedelta

from memecoin_helpers import raw_item
from web_helpers import (
    RUN,
    insert_decision,
    insert_fill,
    insert_portfolio,
    insert_position,
    make_database,
)

from prediction_engine.web.deltas import DatabaseSource, DeltaTracker
from prediction_engine.web.readers import open_readonly

NOW = datetime(2026, 10, 11, 12, tzinfo=UTC)


def tracker(path, **kwargs):
    return DeltaTracker(open_readonly(path), source="paper", clock=lambda: NOW, **kwargs)


def of(messages, kind):
    return [message for message in messages if message.kind == kind]


def test_snapshot_then_only_new_rows(tmp_path):
    database = make_database(tmp_path)
    insert_decision(database, "d1")
    insert_fill(database, "f1")
    delta = tracker(tmp_path / "paper.db")

    first = delta.snapshot()
    assert [m.data["fill_id"] for m in of(first, "fill")] == ["f1"]
    assert [m.data["intent_id"] for m in of(first, "decision")] == ["d1"]
    assert not of(first, "pipeline_event"), "history is not replayed as pulses"
    assert delta.poll() == []

    insert_fill(database, "f2", price="0.5000")
    new = delta.poll()
    fill = of(new, "fill")
    assert [m.data["fill_id"] for m in fill] == ["f2"]
    assert fill[0].data["price"] == "0.5000", "decimal text must be kept verbatim"
    assert sorted(m.data["stage"] for m in of(new, "pipeline_event")) == ["execution", "strategy"]
    assert delta.poll() == []


def test_decisions_carry_the_reason_code_and_a_boolean_flag(tmp_path):
    database = make_database(tmp_path)
    delta = tracker(tmp_path / "paper.db")
    delta.snapshot()
    insert_decision(database, "d1", allowed=False, reason="insufficient_edge")
    insert_decision(database, "d2", allowed=True, reason=None)
    decisions = of(delta.poll(), "decision")
    assert [(m.data["allowed"], m.data["reason_code"]) for m in decisions] == [(False, "insufficient_edge"), (True, None)]


def test_in_place_updates_are_detected_even_when_updated_at_does_not_change(tmp_path):
    database = make_database(tmp_path)
    insert_portfolio(database, cash="100")
    insert_position(database, quantity="5")
    delta = tracker(tmp_path / "paper.db")
    first = delta.snapshot()
    assert of(first, "portfolio")[0].data["cash"] == "100"
    assert of(first, "position")[0].data["quantity"] == "5"
    assert delta.poll() == []

    database.connection.execute("UPDATE portfolio SET cash = '90.5' WHERE run_id = ?", (RUN,))
    database.connection.execute("UPDATE positions SET quantity = '7' WHERE run_id = ?", (RUN,))
    changed = delta.poll()
    assert [m.data["cash"] for m in of(changed, "portfolio")] == ["90.5"]
    assert [m.data["quantity"] for m in of(changed, "position")] == ["7"]
    assert delta.poll() == []


def test_run_status_changes_are_reported_as_health(tmp_path):
    database = make_database(tmp_path)
    delta = tracker(tmp_path / "paper.db")
    runs = of(delta.snapshot(), "health")
    assert runs[0].data["scope"] == "run" and runs[0].data["status"] == "running"
    database.connection.execute("UPDATE runs SET status = 'failed', stop_reason = 'feed lost' WHERE run_id = ?", (RUN,))
    changed = of(delta.poll(), "health")
    assert changed[0].data["status"] == "failed" and changed[0].data["stop_reason"] == "feed lost"


def test_api_call_counter_uses_the_clock_because_it_has_no_timestamp(tmp_path):
    database = make_database(tmp_path)
    database.connection.execute("CREATE TABLE IF NOT EXISTS api_call_counter (month TEXT NOT NULL, provider TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (month, provider))")
    database.connection.execute("INSERT OR REPLACE INTO api_call_counter(month, provider, calls) VALUES ('2026-10', 'gecko', 12)")
    delta = tracker(tmp_path / "paper.db")
    counters = [m for m in delta.snapshot() if m.data.get("scope") == "api_calls"]
    assert counters[0].data == {"scope": "api_calls", "month": "2026-10", "provider": "gecko", "calls": 12}
    assert counters[0].ts == NOW


def test_database_without_engine_tables_is_tolerated(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT)")
    raw.commit()
    raw.close()
    delta = tracker(path)
    assert delta.snapshot() == [] and delta.poll() == []
    assert "fills" in delta.status()["tables_missing"]


def test_poll_is_bounded_by_batch_rows(tmp_path):
    database = make_database(tmp_path)
    delta = tracker(tmp_path / "paper.db", batch_rows=2)
    delta.snapshot()
    for index in range(5):
        insert_decision(database, f"d{index}")
    assert [len(of(delta.poll(), "decision")) for _ in range(4)] == [2, 2, 1, 0]


def test_snapshot_is_bounded_by_snapshot_rows(tmp_path):
    database = make_database(tmp_path)
    for index in range(10):
        insert_decision(database, f"d{index}")
    delta = tracker(tmp_path / "paper.db", snapshot_rows=3)
    assert [m.data["intent_id"] for m in of(delta.snapshot(), "decision")] == ["d7", "d8", "d9"]
    assert delta.poll() == []


def test_unusable_rows_are_skipped_counted_and_do_not_block_later_rows(tmp_path):
    database = make_database(tmp_path)
    delta = tracker(tmp_path / "paper.db")
    delta.snapshot()
    insert_fill(database, "bad", price="not-a-number")
    insert_decision(database, "naive", at="2026-10-11T10:01:00")
    insert_fill(database, "good")
    new = delta.poll()
    assert [m.data["fill_id"] for m in of(new, "fill")] == ["good"]
    assert of(new, "decision") == []
    assert delta.skipped == 2
    assert delta.poll() == []


def test_meme_snapshots_become_asset_ticks(tmp_path):
    database = make_database(tmp_path, "memecoin.db")
    database.connection.execute(
        "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) "
        "VALUES ('solana', 'pool-1', 'geckoterminal', '2026-10-11T10:00:00+00:00', ?)",
        (json.dumps(raw_item("pool-1")),),
    )
    delta = tracker(tmp_path / "memecoin.db")
    ticks = of(delta.snapshot(), "asset_tick")
    assert ticks[0].data["name"] == "pool-1 / SOL"
    assert ticks[0].data["price_usd"] == "0.01" and ticks[0].data["liquidity_usd"] == "20000"

    database.connection.execute(
        "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) "
        "VALUES ('solana', 'pool-2', 'geckoterminal', '2026-10-11T10:00:05+00:00', '{}')",
    )
    assert delta.poll() == [] and delta.skipped == 1


def test_snapshots_from_other_sources_are_skipped_and_counted_until_they_are_supported(tmp_path):
    database = make_database(tmp_path, "memecoin.db")
    database.connection.execute(
        "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) "
        "VALUES ('solana', 'pair-1', 'dexscreener', '2026-10-11T10:00:00+00:00', '{}')"
    )
    delta = tracker(tmp_path / "memecoin.db")
    assert of(delta.snapshot(), "asset_tick") == [] and delta.skipped == 1


def test_status_reports_the_latest_recorded_time_so_the_ui_can_say_how_old_the_data_is(tmp_path):
    database = make_database(tmp_path)
    delta = tracker(tmp_path / "paper.db")
    delta.snapshot()
    assert delta.status()["last_recorded"] == "2026-10-11T10:00:00+00:00", "the run row is recorded data"
    insert_fill(database, "f1", at="2026-10-11T10:02:00+00:00")
    insert_decision(database, "d1", at="2026-10-11T10:01:00+00:00")
    delta.poll()
    assert delta.status()["last_recorded"] == "2026-10-11T10:02:00+00:00", "the latest wins, not the last read"


def test_database_source_waits_for_a_missing_file_then_opens_it(tmp_path):
    path = tmp_path / "paper.db"
    clock = FakeClock()
    source = DatabaseSource(path, source="paper", clock=clock)
    assert source.snapshot() == [] and source.status()["state"] == "missing"
    assert source.poll() == []

    database = make_database(tmp_path)
    clock.advance(1)
    insert_fill(database, "f1")
    first = source.poll()
    assert source.status()["state"] == "ok"
    assert [m.data["fill_id"] for m in of(first, "fill")] == ["f1"]

    insert_fill(database, "f2")
    assert [m.data["fill_id"] for m in of(source.poll(), "fill")] == ["f2"]
    source.close()


def test_database_source_reports_an_unreadable_file_without_raising(tmp_path):
    path = tmp_path / "paper.db"
    path.write_bytes(b"this is not a sqlite database" * 100)
    source = DatabaseSource(path, source="paper", clock=lambda: NOW)
    assert source.poll() == []
    assert source.status()["state"].startswith("error")


def test_database_source_without_a_file_has_no_last_recorded_time(tmp_path):
    assert DatabaseSource(tmp_path / "nope.db", source="paper").status()["last_recorded"] is None


def test_database_source_handles_corruption_during_poll_without_raising(tmp_path):
    path = tmp_path / "paper.db"
    database = make_database(tmp_path)
    insert_fill(database, "f1")

    source = DatabaseSource(path, source="paper", clock=lambda: NOW)
    first = source.poll()
    assert [m.data["fill_id"] for m in of(first, "fill")] == ["f1"]
    assert source.status()["state"] == "ok"

    # Corrupt all database files (main, wal, shm) while connected
    path.write_bytes(b"garbage data")
    (path.parent / (path.name + "-wal")).write_bytes(b"garbage")
    (path.parent / (path.name + "-shm")).write_bytes(b"garbage")

    # poll() should handle the error without raising
    result = source.poll()
    assert result == []
    assert source.status()["state"].startswith("error")

    # Restore a valid database; next poll should re-open and recover
    path.unlink(missing_ok=True)
    (path.parent / (path.name + "-wal")).unlink(missing_ok=True)
    (path.parent / (path.name + "-shm")).unlink(missing_ok=True)
    database = make_database(tmp_path)
    insert_fill(database, "f2")
    recovered = source.poll()
    assert [m.data["fill_id"] for m in of(recovered, "fill")] == ["f2"]
    assert source.status()["state"] == "ok"

    source.close()


def test_database_source_snapshot_closes_previous_connection(tmp_path):
    path = tmp_path / "paper.db"
    database = make_database(tmp_path)
    insert_fill(database, "f1")

    source = DatabaseSource(path, source="paper", clock=lambda: NOW)
    first_snapshot = source.snapshot()
    assert [m.data["fill_id"] for m in of(first_snapshot, "fill")] == ["f1"]
    first_conn = source._connection

    # Take another snapshot; should close the old connection
    insert_fill(database, "f2")
    second_snapshot = source.snapshot()
    assert [m.data["fill_id"] for m in of(second_snapshot, "fill")] == ["f1", "f2"]
    second_conn = source._connection

    # Verify the old connection is closed (trying to use it should fail)
    assert first_conn is not second_conn
    try:
        first_conn.execute("SELECT 1")
        assert False, "old connection should be closed"
    except sqlite3.ProgrammingError:
        pass  # Expected: database connection is closed

    source.close()


class FakeClock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now = self.now + timedelta(seconds=seconds)


def test_database_source_backs_off_while_the_file_is_missing_and_resets_on_success(tmp_path, monkeypatch):
    from prediction_engine.web import deltas

    opens = []
    real = deltas.open_readonly

    def counting(path, **kwargs):
        opens.append(path)
        return real(path, **kwargs)

    monkeypatch.setattr(deltas, "open_readonly", counting)
    clock = FakeClock()
    source = DatabaseSource(tmp_path / "paper.db", source="paper", clock=clock)
    source.poll()
    assert len(opens) == 1 and source.status()["state"] == "missing"
    for waited, expected in ((0.5, 1), (0.6, 2), (1.9, 2), (0.2, 3)):
        clock.advance(waited)
        source.poll()
        assert len(opens) == expected, (waited, expected)
    # waits so far: 1s, then 2s; the next wait is 4s
    clock.advance(3.9)
    source.poll()
    assert len(opens) == 3
    clock.advance(0.2)
    source.poll()
    assert len(opens) == 4
    assert source.status()["state"] == "missing"

    database = make_database(tmp_path)
    insert_fill(database, "f1")
    clock.advance(8.1)
    assert [m.data["fill_id"] for m in of(source.poll(), "fill")] == ["f1"]
    assert source.status()["state"] == "ok"
    source.close()


def test_database_source_backoff_is_capped_at_thirty_seconds(tmp_path):
    clock = FakeClock()
    source = DatabaseSource(tmp_path / "paper.db", source="paper", clock=clock)
    for _ in range(10):
        clock.advance(100)
        source.poll()
    before = source._retry_at
    assert before - clock.now == timedelta(seconds=30)
