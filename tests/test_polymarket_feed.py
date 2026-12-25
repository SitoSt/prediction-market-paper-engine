import asyncio
import base64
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


def five_minute_market(**overrides):
    market = {
        "id": "btc-5m-1",
        "question": "Bitcoin Up or Down - 5 minutes",
        "slug": "bitcoin-up-or-down-5m",
        "outcomes": "[\"Up\", \"Down\"]",
        "clobTokenIds": "[\"yes-token\", \"no-token\"]",
        "tickSize": "0.01",
        "minimumOrderSize": "1",
    }
    market.update(overrides)
    return market


def fee_market_page(**fee_fields):
    return {"markets": [five_minute_market(**fee_fields)], "next_cursor": None}


@pytest.mark.asyncio
async def test_discovery_pages_keyset_and_returns_only_requested_five_minute_market():
    http = FixtureHttp([fixture("markets_page.json"), fixture("markets_page_two.json")])
    discovery = MarketDiscovery(http, page_size=20)

    markets = [market async for market in discovery.list_active_assets(["BTC", "SOL"])]

    assert [market.market_id for market in markets] == ["btc-5m-1", "sol-5m-v2"]
    assert markets[0].token_ids == ["yes-token", "no-token"]
    assert markets[1].token_ids == ["position-up", "position-down"]
    assert markets[0].fee_schedule == FeeSchedule(rate="0.002", formula="shares * rate * p * (1-p)", metadata={"version": "provider:20"})
    assert http.calls == [
        ("/markets/keyset", {"closed": "false", "limit": 20}),
        ("/markets/keyset", {"closed": "false", "limit": 20, "after_cursor": "page-two"}),
    ]


def test_fee_adapter_returns_unknown_without_a_complete_provider_schedule():
    market = Market(market_id="m", token_ids=["up", "down"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")

    result = FeeAdapter().schedule(market)

    assert result == UnknownFee(reason="provider fee metadata is absent")


def test_fee_adapter_keeps_versioned_fee_metadata():
    market = Market(market_id="m", token_ids=["up", "down"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open", fee_schedule=FeeSchedule(rate="0.002", formula="shares * rate * p * (1-p)", metadata={"version": "provider:20"}))

    assert FeeAdapter().schedule(market) == market.fee_schedule


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fee_field", "fee_value"),
    [("feeRateBps", 0), ("feeRateBps", "0"), ("fee_rate_bps", 0), ("fee_rate_bps", "0")],
)
async def test_discovery_keeps_an_explicit_zero_fee_as_a_known_schedule(fee_field, fee_value):
    http = FixtureHttp([fee_market_page(**{fee_field: fee_value})])
    discovery = MarketDiscovery(http)

    markets = [market async for market in discovery.list_active_assets(["BTC"])]

    assert len(markets) == 1
    assert markets[0].fee_schedule == FeeSchedule(rate="0", formula="shares * rate * p * (1-p)", metadata={"version": f"provider:{fee_value}"})
    assert FeeAdapter().schedule(markets[0]) == markets[0].fee_schedule


@pytest.mark.asyncio
async def test_discovery_keeps_unknown_fee_when_provider_omits_the_fee_field():
    http = FixtureHttp([fee_market_page()])
    discovery = MarketDiscovery(http)

    markets = [market async for market in discovery.list_active_assets(["BTC"])]

    assert markets[0].fee_schedule is None
    assert FeeAdapter().schedule(markets[0]) == UnknownFee(reason="provider fee metadata is absent")


@pytest.mark.asyncio
async def test_discovery_keeps_a_market_with_a_non_finite_fee_as_unknown():
    http = FixtureHttp([fee_market_page(feeRateBps="NaN")])
    discovery = MarketDiscovery(http)

    markets = [market async for market in discovery.list_active_assets(["BTC"])]

    assert len(markets) == 1
    assert markets[0].fee_schedule is None
    assert FeeAdapter().schedule(markets[0]) == UnknownFee(reason="provider fee metadata is absent")


@pytest.mark.asyncio
async def test_discovery_falls_back_to_the_secondary_fee_key_when_the_primary_is_empty():
    http = FixtureHttp([fee_market_page(feeRateBps="", fee_rate_bps=20)])
    discovery = MarketDiscovery(http)

    markets = [market async for market in discovery.list_active_assets(["BTC"])]

    assert markets[0].fee_schedule == FeeSchedule(rate="0.002", formula="shares * rate * p * (1-p)", metadata={"version": "provider:20"})
    assert FeeAdapter().schedule(markets[0]) == markets[0].fee_schedule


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


@pytest.mark.parametrize("event_type", ["book", "price_change", "last_trade_price", "tick_size_change", "new_market", "market_resolved"])
def test_normalizer_marks_known_messages_without_required_fields_as_malformed(event_type):
    received = datetime(2026, 10, 8, tzinfo=UTC)

    event = normalize_market_message({"event_type": event_type}, received, 1)

    assert event.event_type == "malformed"
    assert event.raw_payload == {"event_type": event_type}


@pytest.mark.parametrize(
    "payload",
    [
        {"event_type": "book", "asset_id": "yes-token", "bids": "not-a-list", "asks": []},
        {"event_type": "book", "asset_id": "yes-token", "bids": [{"price": "0.48"}], "asks": []},
        {"event_type": "price_change", "price_changes": {"asset_id": "yes-token"}},
        {"event_type": "price_change", "price_changes": [{"asset_id": "yes-token", "price": "0.49"}]},
        {"event_type": "new_market", "id": "btc-5m-2", "assets_ids": "yes-token"},
    ],
    ids=["book-bids-not-list", "book-level-missing-size", "price-changes-not-list", "price-change-entry-missing-fields", "new-market-assets-not-list"],
)
def test_normalizer_marks_known_messages_with_invalid_field_types_as_malformed(payload):
    received = datetime(2026, 10, 8, tzinfo=UTC)

    event = normalize_market_message(payload, received, 1)

    assert event.event_type == "malformed"
    assert event.raw_payload == payload


@pytest.mark.parametrize(
    "payload",
    [
        {"event_type": "book", "asset_id": "yes-token", "bids": [{"price": "abc", "size": "5"}], "asks": []},
        {"event_type": "book", "asset_id": "yes-token", "bids": [{"price": "0.48", "size": "five"}], "asks": []},
        {"event_type": "book", "asset_id": "yes-token", "bids": [{"price": "0.48", "size": "-1"}], "asks": []},
        {"event_type": "book", "asset_id": "yes-token", "bids": [{"price": "0.48", "size": "0"}], "asks": []},
        {"event_type": "book", "asset_id": "yes-token", "bids": [{"price": "1.5", "size": "5"}], "asks": []},
        {"event_type": "book", "asset_id": "yes-token", "bids": [{"price": "NaN", "size": "5"}], "asks": []},
        {"event_type": "price_change", "price_changes": [{"asset_id": "yes-token", "price": "abc", "size": "8", "side": "BUY"}]},
        {"event_type": "price_change", "price_changes": [{"asset_id": "yes-token", "price": "0.49", "size": "-8", "side": "BUY"}]},
    ],
    ids=[
        "book-non-numeric-price", "book-non-numeric-size", "book-negative-size",
        "book-zero-snapshot-size", "book-price-above-one", "book-nan-price",
        "delta-non-numeric-price", "delta-negative-size",
    ],
)
def test_normalizer_marks_semantically_invalid_numbers_as_malformed(payload):
    received = datetime(2026, 10, 8, tzinfo=UTC)

    event = normalize_market_message(payload, received, 1)

    assert event.event_type == "malformed"
    assert event.raw_payload == payload


def test_normalizer_keeps_domain_valid_edge_numbers():
    received = datetime(2026, 10, 8, tzinfo=UTC)

    removal = normalize_market_message({"event_type": "price_change", "price_changes": [{"asset_id": "yes-token", "price": "0", "size": "0", "side": "SELL"}]}, received, 1)

    assert removal.event_type == "book_delta"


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


@pytest.mark.asyncio
async def test_feed_does_not_open_the_snapshot_gate_for_a_malformed_book_message():
    malformed_book = {"event_type": "book", "market": "condition-1", "asset_id": "yes-token", "timestamp": "1782753357257"}
    delta = fixture("market_messages.json")[1]
    connection = ScriptedConnection([json.dumps(malformed_book), json.dumps(delta)])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "malformed"]
    assert events[1].raw_payload == malformed_book


@pytest.mark.asyncio
async def test_feed_emits_a_structurally_invalid_price_change_as_malformed_instead_of_a_delta():
    connection = ScriptedConnection([json.dumps({"event_type": "price_change"})])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "malformed"]
    assert events[1].raw_payload == {"event_type": "price_change"}


@pytest.mark.asyncio
async def test_feed_survives_an_invalid_utf8_binary_frame_and_keeps_processing():
    invalid_utf8 = b"\xff\xfe not utf8"
    connection = ScriptedConnection([invalid_utf8, json.dumps(fixture("market_messages.json")[0])])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "malformed", "book_snapshot"]
    assert base64.b64decode(events[1].raw_payload["raw_bytes"]) == invalid_utf8


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed_payload",
    [
        {"event_type": "price_change", "price_changes": {"asset_id": "yes-token"}},
        {"event_type": "price_change", "price_changes": ["oops"]},
    ],
    ids=["price-changes-dict", "price-changes-entry-strings"],
)
async def test_feed_survives_a_malformed_price_change_payload_and_keeps_processing(malformed_payload):
    connection = ScriptedConnection([json.dumps(malformed_payload), json.dumps(fixture("market_messages.json")[0])])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "malformed", "book_snapshot"]
    assert events[1].raw_payload == malformed_payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed_payload",
    [
        {"event_type": ["book"]},
        {"event_type": {"book": 1}},
        {"type": ["price_change"]},
    ],
    ids=["event-type-list", "event-type-dict", "type-list"],
)
async def test_feed_survives_a_non_string_event_type_and_keeps_processing(malformed_payload):
    connection = ScriptedConnection([json.dumps(malformed_payload), json.dumps(fixture("market_messages.json")[0])])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "malformed", "book_snapshot"]
    assert events[1].raw_payload == malformed_payload


@pytest.mark.asyncio
async def test_feed_does_not_open_the_snapshot_gate_for_a_book_with_invalid_levels():
    invalid_book = {"event_type": "book", "market": "condition-1", "asset_id": "yes-token", "timestamp": "1782753357257", "bids": [{"price": "abc", "size": "5"}], "asks": []}
    delta = fixture("market_messages.json")[1]
    connection = ScriptedConnection([json.dumps(invalid_book), json.dumps(delta)])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "malformed"]
    assert events[1].raw_payload == invalid_book


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "timestamp",
    [10**30, -10**30, "9" * 400, "9" * 5000, float("nan")],
    ids=["huge-int", "huge-negative-int", "400-digit-string", "5000-digit-string", "nan"],
)
async def test_feed_survives_an_unrepresentable_timestamp_and_keeps_processing(timestamp):
    payload = {"event_type": "surprise", "timestamp": timestamp}
    connection = ScriptedConnection([json.dumps(payload), json.dumps(fixture("market_messages.json")[0])])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "unknown", "book_snapshot"]
    assert events[1].provider_timestamp == events[1].received_timestamp


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_id_value", "expected_event_id"),
    [
        ({"a": 1}, None),
        (["x"], None),
        (12345, "12345"),
    ],
    ids=["hash-dict", "hash-list", "hash-int"],
)
async def test_feed_survives_a_non_scalar_event_id_and_keeps_processing(event_id_value, expected_event_id):
    payload = {"event_type": "surprise", "hash": event_id_value}
    connection = ScriptedConnection([json.dumps(payload), json.dumps(fixture("market_messages.json")[0])])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "unknown", "book_snapshot"]
    assert events[1].event_id == expected_event_id


@pytest.mark.asyncio
async def test_feed_survives_a_deeply_nested_frame_and_keeps_processing():
    # Deep enough to raise RecursionError on every CPython build: some 3.12 builds parse 5000 levels fine.
    deep_frame = "[" * 100_000 + "]" * 100_000
    connection = ScriptedConnection([deep_frame, json.dumps(fixture("market_messages.json")[0])])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "malformed", "book_snapshot"]
    assert events[1].raw_payload == {"raw": deep_frame}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frame",
    [
        "9" * 5000,
        '{"event_type":"surprise","x":' + "9" * 5000 + "}",
        "-" + "9" * 5000,
    ],
    ids=["raw-huge-int", "object-embedded-huge-int", "raw-negative-huge-int"],
)
async def test_feed_survives_a_frame_whose_integer_exceeds_the_digit_limit(frame):
    connection = ScriptedConnection([frame, json.dumps(fixture("market_messages.json")[0])])
    websocket = ScriptedWebSocket([connection])
    market = Market(market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"], title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open")
    feed = MarketFeed(websocket, reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)

    events = [event async for event in feed.subscribe([market])]

    assert [event.event_type for event in events] == ["connection_state", "malformed", "book_snapshot"]
    assert events[1].raw_payload == {"raw": frame}


@pytest.mark.asyncio
async def test_discovery_skips_a_market_whose_token_ids_are_unparseable_nested_json():
    bad = five_minute_market(id="btc-bad", clobTokenIds="[" * 5000 + "]" * 5000)
    http = FixtureHttp([{"markets": [bad, five_minute_market()], "next_cursor": None}])
    discovery = MarketDiscovery(http)

    markets = [market async for market in discovery.list_active_assets(["BTC"])]

    assert [market.market_id for market in markets] == ["btc-5m-1"]


@pytest.mark.asyncio
async def test_discovery_skips_a_market_whose_outcome_map_is_not_nested_objects():
    bad = five_minute_market(id="btc-bad", clobTokenIds=None, outcomes={"yes": "not-a-dict", "no": "not-a-dict"})
    http = FixtureHttp([{"markets": [bad, five_minute_market()], "next_cursor": None}])
    discovery = MarketDiscovery(http)

    markets = [market async for market in discovery.list_active_assets(["BTC"])]

    assert [market.market_id for market in markets] == ["btc-5m-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "broken_page",
    [
        {"markets": "garbage", "next_cursor": "page-two"},
        {"markets": [42], "next_cursor": "page-two"},
    ],
    ids=["markets-string", "markets-junk-entry"],
)
async def test_discovery_survives_a_page_with_a_broken_markets_field(broken_page):
    http = FixtureHttp([broken_page, {"markets": [five_minute_market()], "next_cursor": None}])
    discovery = MarketDiscovery(http)

    markets = [market async for market in discovery.list_active_assets(["BTC"])]

    assert [market.market_id for market in markets] == ["btc-5m-1"]


@pytest.mark.asyncio
async def test_discovery_survives_a_page_that_is_not_an_object():
    http = FixtureHttp([[], {"markets": [five_minute_market()], "next_cursor": None}])
    discovery = MarketDiscovery(http)

    markets = [market async for market in discovery.list_active_assets(["BTC"])]

    assert markets == []
    assert len(http.calls) == 1


@pytest.mark.asyncio
async def test_update_assets_sends_dynamic_subscribe_and_unsubscribe_on_the_live_connection():
    connection = ScriptedConnection([])
    connection.recv = lambda: asyncio.sleep(3600)
    sent = []

    async def send(message):
        sent.append(json.loads(message))

    connection.send = send
    feed = MarketFeed(ScriptedWebSocket([connection]), reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)
    first = [market_stub("m1", "a", "b")]
    stream = feed.subscribe(first)
    assert (await anext(stream)).raw_payload == {"state": "connected"}
    task = asyncio.create_task(anext(stream))
    await asyncio.sleep(0.01)

    await feed.update_assets(add=["c", "d", "c"], remove=["a", "zzz"])

    assert sent[1] == {"assets_ids": ["c", "d"], "operation": "subscribe", "custom_feature_enabled": True}
    assert sent[2] == {"assets_ids": ["a"], "operation": "unsubscribe", "custom_feature_enabled": True}
    assert feed._asset_ids == ["b", "c", "d"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_reconnect_resubscribes_the_current_asset_set():
    live = ScriptedConnection([], error=ConnectionError("drop"))
    live.recv = _recv_after(0.05, ConnectionError("drop"))
    second = ScriptedConnection([])
    feed = MarketFeed(ScriptedWebSocket([live, second]), reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001)
    events = []

    async def consume():
        async for event in feed.subscribe([market_stub("m1", "a", "b")]):
            events.append(event)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.01)
    await feed.update_assets(add=["c"], remove=["a"])
    await asyncio.wait_for(task, 2)

    assert json.loads(second.sent[0])["assets_ids"] == ["b", "c"]


def _recv_after(delay, error):
    async def recv():
        await asyncio.sleep(delay)
        raise error
    return recv


def market_stub(market_id, yes, no):
    return Market(market_id=market_id, token_ids=[yes, no], outcomes=["Up", "Down"], title="t", rules="r", resolution_source="s", status="open", tick_size="0.01", minimum_size="1")
