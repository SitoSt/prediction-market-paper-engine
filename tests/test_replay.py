"""Replay must reproduce the live pipeline from a stored recording, deterministically."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from test_service import (
    ScriptedConnection,
    book_message,
    build_service,
    crossing_messages,
    make_config,
    run_service,
)

from prediction_engine.domain import ReferencePrice
from prediction_engine.replay import ReplayRunner, load_replay_items
from prediction_engine.storage import (
    Database,
    MarketRepository,
    ReferencePriceRepository,
)

START = datetime(2000, 1, 1, tzinfo=UTC)
END = datetime(2100, 1, 1, tzinfo=UTC)


async def record(tmp_path, messages=None):
    service = build_service(tmp_path, connections=[ScriptedConnection(messages or crossing_messages())])
    return await run_service(service)


def summarize(path):
    db = Database.open_readonly(path)
    try:
        fills = [tuple(row) for row in db.connection.execute(
            "SELECT intent_id, token_id, quantity, price, fee FROM fills ORDER BY intent_id, token_id")]
        decisions = [tuple(row) for row in db.connection.execute(
            "SELECT intent_id, allowed, reason_code, blocked_by FROM risk_decisions ORDER BY decision_id")]
        return fills, decisions
    finally:
        db.connection.close()


async def replay(tmp_path, source_path, name, *, config=None, run_id="replay-1", speed=0.0, sleep=None):
    source = Database.open_readonly(source_path)
    try:
        markets = MarketRepository(source).load_all()
        kwargs = {"sleep": sleep} if sleep is not None else {}
        runner = ReplayRunner(
            config or make_config(tmp_path), markets=markets, database_path=tmp_path / name, run_id=run_id, **kwargs,
        )
        run = await runner.run(load_replay_items(source, START, END), speed, started_at=START)
    finally:
        source.connection.close()
    return run, tmp_path / name


@pytest.mark.asyncio
async def test_replay_reproduces_the_recorded_run(tmp_path):
    await record(tmp_path)
    recorded_fills, recorded_decisions = summarize(tmp_path / "paper.db")
    assert recorded_fills, "the recording must contain fills for the comparison to mean anything"

    run, path = await replay(tmp_path, tmp_path / "paper.db", "replay.db")

    assert run.status == "completed"
    assert run.stop_reason == "replay_complete"
    assert run.run_id == "replay-1"
    assert summarize(path) == (recorded_fills, recorded_decisions)


@pytest.mark.asyncio
async def test_identical_input_and_config_replay_identically(tmp_path):
    await record(tmp_path)
    _, first = await replay(tmp_path, tmp_path / "paper.db", "a.db")
    _, second = await replay(tmp_path, tmp_path / "paper.db", "b.db")
    assert summarize(first) == summarize(second)


@pytest.mark.asyncio
async def test_replay_never_mutates_the_source_recording(tmp_path):
    await record(tmp_path)
    source = tmp_path / "paper.db"

    def snapshot():
        db = Database.open_readonly(source)
        try:
            return {
                table: db.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("raw_events", "fills", "intents", "risk_decisions", "runs")
            }
        finally:
            db.connection.close()

    before = snapshot()
    await replay(tmp_path, source, "replay.db")
    assert snapshot() == before
    db = Database.open_readonly(source)
    with pytest.raises(Exception, match="readonly"):
        db.connection.execute("DELETE FROM fills")
    db.connection.close()


@pytest.mark.asyncio
async def test_changed_latency_changes_the_replay(tmp_path):
    await record(tmp_path)
    baseline_fills, _ = summarize((await replay(tmp_path, tmp_path / "paper.db", "base.db"))[1])
    slow = make_config(tmp_path).model_copy(update={"latency_ms": 60_000})

    _, path = await replay(tmp_path, tmp_path / "paper.db", "slow.db", config=slow)

    fills, _ = summarize(path)
    assert baseline_fills
    assert fills != baseline_fills, "a latency beyond the book age bound must stop the fills"


@pytest.mark.asyncio
async def test_changed_depth_changes_the_replay(tmp_path):
    deep = tmp_path / "deep"
    thin = tmp_path / "thin"
    deep.mkdir()
    thin.mkdir()
    await record(deep, [
        book_message("yes-token", bid=("0.38", "100"), ask=("0.40", "100"), event_id="y"),
        book_message("no-token", bid=("0.53", "100"), ask=("0.55", "100"), event_id="n"),
    ])
    await record(thin, [
        book_message("yes-token", bid=("0.38", "2"), ask=("0.40", "2"), event_id="y"),
        book_message("no-token", bid=("0.53", "2"), ask=("0.55", "2"), event_id="n"),
    ])
    deep_fills, _ = summarize((await replay(tmp_path, deep / "paper.db", "deep-replay.db"))[1])
    thin_fills, _ = summarize((await replay(tmp_path, thin / "paper.db", "thin-replay.db"))[1])
    assert deep_fills != thin_fills


@pytest.mark.asyncio
async def test_speed_scales_recorded_delays(tmp_path):
    await record(tmp_path)
    source = Database.open_readonly(tmp_path / "paper.db")
    items = list(load_replay_items(source, START, END))
    source.connection.close()
    assert len(items) >= 2
    span = (items[-1].received_timestamp - START).total_seconds()

    async def run_with(speed):
        delays = []

        async def fake_sleep(seconds):
            delays.append(seconds)

        await replay(tmp_path, tmp_path / "paper.db", f"speed-{speed}.db", speed=speed, sleep=fake_sleep)
        return delays

    assert await run_with(0) == []
    assert sum(await run_with(4)) == pytest.approx(span / 4)


@pytest.mark.asyncio
async def test_negative_speed_is_rejected(tmp_path):
    await record(tmp_path)
    with pytest.raises(ValueError, match="speed"):
        await replay(tmp_path, tmp_path / "paper.db", "bad.db", speed=-1)


@pytest.mark.asyncio
async def test_existing_replay_database_is_never_overwritten(tmp_path):
    await record(tmp_path)
    await replay(tmp_path, tmp_path / "paper.db", "replay.db")
    with pytest.raises(FileExistsError):
        await replay(tmp_path, tmp_path / "paper.db", "replay.db")


@pytest.mark.asyncio
async def test_reference_prices_merge_with_events_in_receipt_order(tmp_path):
    await record(tmp_path)
    source = Database.open_readonly(tmp_path / "paper.db")
    events = list(load_replay_items(source, START, END))
    source.connection.close()
    middle = events[1].received_timestamp
    writable = Database.open(tmp_path / "paper.db")
    ReferencePriceRepository(writable).record(
        "BTC", "provider", "spot", Decimal(100), middle, middle, metadata={"is_snapshot": False, "source": "test-src"},
    )
    writable.close()

    source = Database.open_readonly(tmp_path / "paper.db")
    merged = list(load_replay_items(source, START, END))
    source.connection.close()

    assert len(merged) == len(events) + 1
    kinds = [isinstance(item, ReferencePrice) for item in merged]
    assert kinds.count(True) == 1
    price = merged[kinds.index(True)]
    assert price.source == "test-src"
    stamps = [item.received_timestamp for item in merged]
    assert stamps == sorted(stamps)


@pytest.mark.asyncio
async def test_replay_warns_when_the_range_misses_the_books_state(tmp_path):
    await record(tmp_path)
    source = Database.open_readonly(tmp_path / "paper.db")
    markets = MarketRepository(source).load_all()
    base = next(load_replay_items(source, START, END))
    source.connection.close()
    # A mid-session window holds deltas but no snapshot and no (re)connect event.
    only_delta = base.model_copy(update={"event_type": "book_delta", "raw_payload": {"price_changes": []}})
    runner = ReplayRunner(make_config(tmp_path), markets=markets, database_path=tmp_path / "w.db", run_id="w")

    await runner.run([only_delta], 0.0, started_at=START)

    assert runner.warnings and "range" in runner.warnings[0]
