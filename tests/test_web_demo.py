import json
from datetime import UTC, datetime, timedelta

import pytest
from memecoin_helpers import raw_item
from web_helpers import make_database

from prediction_engine.web.demo import (
    ReplaySource,
    recorded_messages,
    synthetic_messages,
)
from prediction_engine.web.messages import Message
from prediction_engine.web.readers import open_readonly

T0 = datetime(2026, 10, 11, 12, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def tick(second):
    return Message(kind="asset_tick", ts=T0 + timedelta(seconds=second), source="demo", mode="demo", data={"s": second})


def test_synthetic_data_is_deterministic_and_labelled():
    first = synthetic_messages(seed=3, steps=60)
    second = synthetic_messages(seed=3, steps=60)
    assert [m.to_wire() for m in first] == [m.to_wire() for m in second]
    assert {m.mode for m in first} == {"synthetic"} and {m.source for m in first} == {"synthetic"}
    assert synthetic_messages(seed=4, steps=60) != first


def test_synthetic_data_exercises_every_message_kind_with_text_money():
    messages = synthetic_messages()
    assert {m.kind for m in messages} == {"portfolio", "position", "fill", "decision", "asset_tick", "pipeline_event", "health"}
    assert {m.data["stage"] for m in messages if m.kind == "pipeline_event"} == {"sources", "strategy", "risk", "execution", "ledger"}
    assert all(isinstance(m.data["price_usd"], str) for m in messages if m.kind == "asset_tick")
    assert all(isinstance(m.data["cash"], str) for m in messages if m.kind == "portfolio")
    assert [m.ts for m in messages] == sorted(m.ts for m in messages)
    assert any(m.data["allowed"] for m in messages if m.kind == "decision")
    assert any(not m.data["allowed"] and m.data["reason_code"] for m in messages if m.kind == "decision")


def test_replay_source_releases_messages_by_elapsed_time_and_rebases_timestamps():
    clock = Clock()
    source = ReplaySource([tick(0), tick(10), tick(20)], speed=10, clock=clock)
    assert source.snapshot() == []
    first = source.poll()
    assert [m.data["s"] for m in first] == [0] and first[0].ts == T0
    clock.advance(1)  # one real second = ten recorded seconds
    second = source.poll()
    assert [m.data["s"] for m in second] == [10] and second[0].ts == T0 + timedelta(seconds=1)
    clock.advance(1)
    assert [m.data["s"] for m in source.poll()] == [20]


def test_replay_source_loops_with_increasing_timestamps():
    clock = Clock()
    source = ReplaySource([tick(0), tick(10)], speed=10, clock=clock)
    source.snapshot()
    seen = []
    for _ in range(6):
        seen.extend(source.poll())
        clock.advance(1)
    assert source.cycles >= 2
    assert [m.ts for m in seen] == sorted(m.ts for m in seen)


def test_replay_source_handles_no_messages_and_bad_speed():
    assert ReplaySource([], clock=Clock()).poll() == []
    assert ReplaySource([], clock=Clock()).status()["state"] == "empty"
    with pytest.raises(ValueError):
        ReplaySource([tick(0)], speed=0)


def test_recorded_messages_come_from_snapshots_oldest_first_and_skip_unusable_rows(tmp_path):
    database = make_database(tmp_path, "memecoin.db")
    for second, raw in ((0, raw_item("pool-1")), (5, {}), (10, raw_item("pool-2", price="0.02"))):
        database.connection.execute(
            "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) "
            "VALUES ('solana', 'p', 'geckoterminal', ?, ?)",
            (f"2026-10-11T10:00:{second:02d}+00:00", json.dumps(raw)),
        )
    messages = recorded_messages(open_readonly(tmp_path / "memecoin.db"))
    ticks = [m for m in messages if m.kind == "asset_tick"]
    assert [m.data["name"] for m in ticks] == ["pool-1 / SOL", "pool-2 / SOL"]
    assert {m.mode for m in messages} == {"demo"}
    assert len([m for m in messages if m.kind == "pipeline_event"]) == 2


def test_recorded_messages_on_a_database_without_snapshots_is_empty(tmp_path):
    make_database(tmp_path, "empty.db").connection.execute("DROP TABLE meme_snapshots")
    assert recorded_messages(open_readonly(tmp_path / "empty.db")) == []


def test_demo_flows_do_not_create_or_modify_any_file(tmp_path):
    database = make_database(tmp_path, "memecoin.db")
    database.connection.execute(
        "INSERT INTO meme_snapshots(network, pool_address, source, received_timestamp, raw_json) "
        "VALUES ('solana', 'pool-1', 'geckoterminal', '2026-10-11T10:00:00+00:00', ?)",
        (json.dumps(raw_item("pool-1")),),
    )
    database.close()

    def fingerprint():
        return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in tmp_path.iterdir())

    before = fingerprint()
    clock = Clock()
    connection = open_readonly(tmp_path / "memecoin.db", immutable=True)
    source = ReplaySource(recorded_messages(connection), clock=clock)
    source.snapshot()
    clock.advance(5)
    source.poll()
    ReplaySource(synthetic_messages(steps=20), label="synthetic", clock=clock).poll()
    connection.close()
    assert fingerprint() == before, "an immutable read-only open must not create -wal/-shm or touch the file"


def test_replay_status_reports_the_last_emitted_time():
    clock = Clock()
    source = ReplaySource([tick(0), tick(10)], speed=10, clock=clock)
    assert source.status()["last_recorded"] is None
    source.snapshot()
    source.poll()
    assert source.status()["last_recorded"] == T0.isoformat()


def test_replay_source_sorts_messages_by_timestamp():
    source = ReplaySource([tick(10), tick(0), tick(5)], speed=10, clock=Clock())
    source.snapshot()
    assert [m.data["s"] for m in source._messages] == [0, 5, 10]


def test_replay_source_zero_span_emits_once_per_second_of_real_time():
    clock = Clock()
    source = ReplaySource([tick(0)], speed=10, clock=clock)
    source.snapshot()
    emitted = [len(source.poll()) for _ in range(3)]
    assert emitted == [1, 0, 0] and source.cycles == 0
    clock.advance(1)
    assert len(source.poll()) == 0 and source.cycles == 1
    assert len(source.poll()) == 1


@pytest.mark.parametrize("speed", [float("nan"), float("inf"), -1.0, 0.0])
def test_replay_source_rejects_non_finite_or_non_positive_speed(speed):
    with pytest.raises(ValueError):
        ReplaySource([tick(0)], speed=speed)


@pytest.mark.parametrize("seed", range(8))
def test_every_synthetic_seed_emits_all_message_kinds(seed):
    kinds = {m.kind for m in synthetic_messages(seed=seed, steps=60)}
    assert kinds == {"portfolio", "position", "fill", "decision", "asset_tick", "pipeline_event", "health"}
