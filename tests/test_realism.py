"""Paper-realism policies: depth is not re-sold while it stays crossed, and latency moves the fill book.

Every test replays hand-timed events through ``ReplayRunner`` (which drives the same
``RecordService`` code as ``record``), so receipt times are exact and deterministic.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_service import MARKET, FixtureHttp, ScriptedIntentsStrategy, make_config

from prediction_engine.domain import MarketEvent
from prediction_engine.replay import ReplayRunner
from prediction_engine.storage import Database
from prediction_engine.strategies import CompleteSetStrategy
from prediction_engine.venues.polymarket import (
    MarketDiscovery,
    normalize_market_message,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def at(milliseconds: int) -> datetime:
    return T0 + timedelta(milliseconds=milliseconds)


def connected(when: datetime) -> MarketEvent:
    return MarketEvent(
        event_type="connection_state", raw_payload={"state": "connected"}, provider_timestamp=when,
        received_timestamp=when, source="polymarket.market_ws", schema_version="public-market-ws-v1",
    )


class Feed:
    """Builds normalized events with the local arrival counter the book state expects."""

    def __init__(self):
        self.counter = 0
        self.items = []

    def connect(self, ms):
        self.items.append(connected(at(ms)))

    def snapshot(self, ms, token, *, bid=("0.38", "10"), ask=("0.40", "10")):
        self.counter += 1
        payload = {
            "event_type": "book", "asset_id": token,
            "bids": [{"price": bid[0], "size": bid[1]}], "asks": [{"price": ask[0], "size": ask[1]}],
        }
        self.items.append(normalize_market_message(payload, at(ms), self.counter))

    def delta(self, ms, token, *, side="BUY", price, size):
        self.counter += 1
        payload = {"event_type": "price_change", "price_changes": [
            {"asset_id": token, "side": side, "price": price, "size": size}]}
        self.items.append(normalize_market_message(payload, at(ms), self.counter))


async def markets():
    return [m async for m in MarketDiscovery(FixtureHttp([{"markets": [MARKET], "next_cursor": None}])).list_active_assets(["BTC"])]


async def replay(tmp_path, name, items, strategy, *, latency_ms):
    config = make_config(tmp_path).model_copy(update={"latency_ms": latency_ms})
    runner = ReplayRunner(
        config, markets=await markets(), database_path=tmp_path / name, run_id=name, strategies=[strategy],
    )
    await runner.run(items, started_at=T0)
    db = Database.open_readonly(tmp_path / name)
    try:
        fills = [tuple(row) for row in db.connection.execute(
            "SELECT intent_id, token_id, quantity, price FROM fills ORDER BY fill_id")]
        decisions = [tuple(row) for row in db.connection.execute(
            "SELECT intent_id, allowed, reason_code, blocked_by FROM risk_decisions ORDER BY decision_id")]
    finally:
        db.connection.close()
    return fills, decisions


def buy(intent_id, *, limit="0.42", quantity=1, token="yes-token"):
    return {"intent_id": intent_id, "token_id": token, "opportunity_id": intent_id, "pair_id": None,
            "quantity": quantity, "limit_price": limit}


def one_intent_feed(*, second_ask):
    """Decision on the yes snapshot at +0ms; the ask then moves at +200ms; later events at +600ms."""
    feed = Feed()
    feed.connect(0)
    feed.snapshot(0, "yes-token")
    feed.snapshot(200, "yes-token", bid=("0.38", "10"), ask=(second_ask, "10"))
    feed.snapshot(600, "yes-token", bid=("0.38", "10"), ask=(second_ask, "10"))
    return feed.items


# ------------------------------------------------------------------ latency


@pytest.mark.asyncio
async def test_book_moving_away_during_latency_gives_no_fill(tmp_path):
    items = one_intent_feed(second_ask="0.60")
    script = lambda: ScriptedIntentsStrategy([[buy("a")]])

    instant, _ = await replay(tmp_path, "l0.db", items, script(), latency_ms=0)
    delayed, decisions = await replay(tmp_path, "l500.db", items, script(), latency_ms=500)

    assert [(f[2], f[3]) for f in instant] == [("1", "0.40")]
    assert delayed == [], "the ask left the limit before decision_at + latency"
    assert decisions[0][1] == 1, "the risk verdict at decision time is still persisted as allowed"


@pytest.mark.asyncio
async def test_book_moving_against_us_during_latency_gives_a_worse_fill(tmp_path):
    items = one_intent_feed(second_ask="0.41")
    script = lambda: ScriptedIntentsStrategy([[buy("a")]])

    instant, _ = await replay(tmp_path, "l0.db", items, script(), latency_ms=0)
    delayed, _ = await replay(tmp_path, "l500.db", items, script(), latency_ms=500)

    assert Decimal(delayed[0][3]) > Decimal(instant[0][3])
    assert delayed[0][3] == "0.41"


@pytest.mark.asyncio
async def test_execution_uses_the_book_just_before_the_first_event_at_or_after_the_due_time(tmp_path):
    feed = Feed()
    feed.connect(0)
    feed.snapshot(0, "yes-token")
    feed.snapshot(499, "yes-token", ask=("0.41", "10"))
    feed.snapshot(500, "yes-token", ask=("0.60", "10"))  # received exactly at the due instant: NOT yet applied
    fills, _ = await replay(tmp_path, "edge.db", feed.items, ScriptedIntentsStrategy([[buy("a")]]), latency_ms=500)
    assert [f[3] for f in fills] == ["0.41"]


@pytest.mark.asyncio
async def test_identical_latency_replays_are_identical(tmp_path):
    items = one_intent_feed(second_ask="0.41")
    first = await replay(tmp_path, "a.db", items, ScriptedIntentsStrategy([[buy("a")]]), latency_ms=500)
    second = await replay(tmp_path, "b.db", items, ScriptedIntentsStrategy([[buy("a")]]), latency_ms=500)
    assert first == second


@pytest.mark.asyncio
async def test_intent_pending_at_session_end_never_executes_and_is_persisted_as_gated(tmp_path):
    feed = Feed()
    feed.connect(0)
    feed.snapshot(0, "yes-token")
    feed.snapshot(100, "yes-token")
    fills, decisions = await replay(tmp_path, "end.db", feed.items, ScriptedIntentsStrategy([[buy("a")]]), latency_ms=500)
    assert fills == []
    assert decisions == [("a", 1, None, "session_ended_before_execution")]


@pytest.mark.asyncio
async def test_pending_depth_is_reserved_so_the_window_cannot_be_double_sold(tmp_path):
    feed2 = Feed()
    feed2.connect(0)
    feed2.snapshot(0, "yes-token", ask=("0.40", "2"))
    feed2.delta(100, "yes-token", side="SELL", price="0.40", size="2")
    feed2.delta(200, "yes-token", side="SELL", price="0.40", size="2")
    feed2.delta(300, "yes-token", side="SELL", price="0.40", size="2")
    feed2.delta(700, "yes-token", side="BUY", price="0.30", size="1")
    script = ScriptedIntentsStrategy([[], [buy("a", quantity=2)], [buy("b", quantity=2)], [buy("c")], []])
    fills, _ = await replay(tmp_path, "res.db", feed2.items, script, latency_ms=500)
    assert [(f[0], f[2]) for f in fills] == [("a", "2")], "b and c find the level reserved/consumed"


# ----------------------------------------------------------------- stacking


@pytest.mark.asyncio
async def test_a_consumed_level_is_not_sold_twice_until_it_is_replenished(tmp_path):
    feed = Feed()
    feed.connect(0)
    feed.snapshot(0, "yes-token", ask=("0.40", "2"))
    for ms in (10, 20):  # same size: nothing replenished
        feed.delta(ms, "yes-token", side="SELL", price="0.40", size="2")
    feed.delta(30, "yes-token", side="SELL", price="0.40", size="5")  # size increase: replenished
    feed.delta(40, "yes-token", side="SELL", price="0.40", size="5")
    script = ScriptedIntentsStrategy([[], [buy("a", quantity=2)], [buy("b")], [buy("c", quantity=3)], [buy("d", quantity=3)]])

    fills, decisions = await replay(tmp_path, "stack.db", feed.items, script, latency_ms=0)

    assert [(f[0], f[2]) for f in fills] == [("a", "2"), ("c", "3")]
    assert ("b", 0) == decisions[1][:2], "the consumed level shows no depth to the risk gate"
    assert [d[0] for d in decisions if d[1] == 0] == ["b", "d"]


@pytest.mark.asyncio
async def test_a_new_snapshot_replenishes_consumed_depth(tmp_path):
    feed = Feed()
    feed.connect(0)
    feed.snapshot(0, "yes-token", ask=("0.40", "2"))
    feed.delta(10, "yes-token", side="SELL", price="0.40", size="2")
    feed.snapshot(20, "yes-token", ask=("0.40", "2"))
    script = ScriptedIntentsStrategy([[buy("a", quantity=2)], [], [buy("b", quantity=2)]])
    fills, _ = await replay(tmp_path, "snap.db", feed.items, script, latency_ms=0)
    assert [f[0] for f in fills] == ["a", "b"], "b is decided after the snapshot replenished the level"


@pytest.mark.asyncio
async def test_complete_set_does_not_stack_sets_on_a_book_that_keeps_crossing(tmp_path):
    feed = Feed()
    feed.connect(0)
    feed.snapshot(0, "no-token", bid=("0.53", "10"), ask=("0.55", "10"))
    feed.snapshot(10, "yes-token", bid=("0.38", "10"), ask=("0.40", "10"))
    for index in range(1, 9):  # unrelated bid-side churn keeps the asks crossing
        feed.delta(10 + index * 10, "yes-token", side="BUY", price="0.37", size=str(index))
    strategy = CompleteSetStrategy(settings=make_config(tmp_path).strategy)

    fills, _ = await replay(tmp_path, "cs.db", feed.items, strategy, latency_ms=0)

    for token, depth in (("yes-token", 10), ("no-token", 10)):
        taken = sum(Decimal(f[2]) for f in fills if f[1] == token)
        assert 0 < taken <= depth, f"{token} sold {taken} against {depth} visible"
