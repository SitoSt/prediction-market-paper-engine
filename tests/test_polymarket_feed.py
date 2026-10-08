import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from prediction_engine.domain import BookDelta, BookSnapshot, FeeSchedule, Market
from prediction_engine.venues.polymarket import (
    FeeAdapter,
    MarketDiscovery,
    MarketFeed,
    UnknownFee,
    book_deltas_from_event,
    book_snapshot_from_event,
    normalize_market_message,
)

FIXTURES = Path(__file__).parent / "fixtures" / "polymarket"


class FixtureHttp:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    async def get_json(self, path, params):
        self.calls.append((path, params))
        return self.pages.pop(0)


class ScriptedConnection:
    def __init__(self, messages, error=None):
        self.messages = list(messages)
        self.error = error
        self.sent = []

    async def send(self, message):
        self.sent.append(message)

    async def recv(self):
        if self.messages:
            return self.messages.pop(0)
        if self.error is not None:
            error, self.error = self.error, None
            raise error
        raise StopAsyncIteration

    async def close(self):
        pass


class ScriptedWebSocket:
    def __init__(self, connections):
        self.connections = list(connections)

    async def connect(self, url):
        connection = self.connections.pop(0)
        if isinstance(connection, Exception):
            raise connection
        return connection


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


@pytest.mark.asyncio
async def test_discovery_pages_keyset_and_returns_only_requested_five_minute_market():
    http = FixtureHttp([fixture("markets_page.json"), fixture("markets_page_two.json")])
    discovery = MarketDiscovery(http, page_size=20)

    markets = [market async for market in discovery.list_active_assets(["BTC", "SOL"])]

    assert [market.market_id for market in markets] == ["btc-5m-1", "sol-5m-v2"]
    assert markets[0].token_ids == ["yes-token", "no-token"]
    assert markets[1].token_ids == ["position-up", "position-down"]
    assert markets[0].fee_schedule == FeeSchedule(rate="0.002", formula="taker fee rate * price * size", metadata={"version": "provider:20"})
    assert http.calls == [
        ("/markets/keyset", {"closed": "false", "limit": 20}),
        ("/markets/keyset", {"closed": "false", "limit": 20, "after_cursor": "page-two"}),
    ]


def test_fee_adapter_returns_unknown_without_a_complete_provider_schedule():
    market = Market(market_id="m", token_ids=["up", "down"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")

    result = FeeAdapter().schedule(market)

    assert result == UnknownFee(reason="provider fee metadata is absent")


def test_fee_adapter_keeps_versioned_fee_metadata():
    market = Market(market_id="m", token_ids=["up", "down"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open", fee_schedule=FeeSchedule(rate="0.002", formula="taker fee rate * price * size", metadata={"version": "provider:20"}))

    assert FeeAdapter().schedule(market) == market.fee_schedule


def test_normalizer_handles_documented_market_messages_and_preserves_raw_payload():
    received = datetime(2026, 10, 8, tzinfo=UTC)
    events = [normalize_market_message(message, received, 7) for message in fixture("market_messages.json")]

    assert [event.event_type for event in events] == ["book_snapshot", "book_delta", "last_trade", "tick_size_change", "market_resolved", "new_market"]
    assert events[0].raw_payload["bids"][0]["price"] == "0.48"
    assert events[1].sequence is None
    assert events[1].raw_payload["local_arrival_counter"] == 7
    assert events[1].raw_payload["sequence_kind"] == "synthetic_local_arrival_only"
    assert events[2].provider_timestamp < received


def test_book_normalizers_use_the_explicit_local_arrival_counter_for_price_changes_only():
    received = datetime(2026, 10, 8, tzinfo=UTC)
    snapshot_event = normalize_market_message(fixture("market_messages.json")[0], received, 4)
    delta_event = normalize_market_message(fixture("market_messages.json")[1], received, 5)

    assert book_snapshot_from_event(snapshot_event) == BookSnapshot(
        token_id="yes-token", sequence=4, bids={"0.48": "10"}, asks={"0.52": "12"}
    )
    assert book_deltas_from_event(delta_event) == [
        BookDelta(token_id="yes-token", sequence=5, side="bid", price="0.49", size="8")
    ]


def test_normalizer_marks_unknown_and_malformed_messages_without_losing_input():
    received = datetime(2026, 10, 8, tzinfo=UTC)

    unknown = normalize_market_message({"event_type": "surprise", "timestamp": "1782753357257"}, received, 1)
    malformed = normalize_market_message("not-json", received, 2)

    assert unknown.event_type == "unknown"
    assert unknown.raw_payload["event_type"] == "surprise"
    assert malformed.event_type == "malformed"
    assert malformed.raw_payload == {"raw": "not-json"}


@pytest.mark.asyncio
async def test_feed_resubscribes_after_reconnect_and_suppresses_deltas_until_a_new_book_snapshot():
    messages = fixture("market_messages.json")
    first = ScriptedConnection([json.dumps(messages[0])], error=ConnectionError("dropped"))
    second = ScriptedConnection([json.dumps(messages[1]), json.dumps(messages[0]), json.dumps(messages[1])])
    websocket = ScriptedWebSocket([first, second])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "book_snapshot", "connection_state", "connection_state", "connection_state", "book_snapshot", "book_delta"]
    assert events[4].raw_payload["state"] == "resync_required"
    for connection in (first, second):
        subscription = json.loads(connection.sent[0])
        assert subscription == {"assets_ids": ["yes-token", "no-token"], "type": "market", "custom_feature_enabled": True}
