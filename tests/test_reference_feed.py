import asyncio
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from prediction_engine.config import AppConfig
from prediction_engine.domain import (
    ReferenceFeedAvailability,
    ReferenceFeedDiagnostic,
    ReferencePrice,
)
from prediction_engine.feeds.reference import (
    REFERENCE_SYMBOL_MAP,
    REFERENCE_WS_URL,
    ReferenceCredentials,
    ReferencePriceFeed,
    credentials_from_settings,
    normalize_reference_messages,
    provider_symbol,
)

FIXTURES = Path(__file__).parent / "fixtures" / "reference"

NOW = datetime(2026, 10, 8, 12, 0, 1, tzinfo=UTC)
NAIVE = datetime.fromisoformat("2026-10-08T12:00:01")


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


def price(**overrides):
    fields = {
        "symbol": "BTC",
        "provider": "polybolt",
        "source": "polybolt.ws-live-v2",
        "value_kind": "spot",
        "price": Decimal("78794.15"),
        "provider_timestamp": datetime(2026, 10, 8, 12, 0, tzinfo=UTC),
        "received_timestamp": NOW,
        "is_snapshot": False,
    }
    fields.update(overrides)
    return ReferencePrice(**fields)


def test_reference_price_normalizes_timestamps_to_utc_and_keeps_decimal_price():
    result = price(
        provider_timestamp=datetime(2026, 10, 8, 7, 0, tzinfo=UTC),
        received_timestamp=datetime(2026, 10, 8, 8, 0, tzinfo=UTC),
    )

    assert isinstance(result.price, Decimal)
    assert result.provider_timestamp == datetime(2026, 10, 8, 7, 0, tzinfo=UTC)
    assert result.received_timestamp.tzinfo is UTC


def test_reference_price_rejects_naive_timestamps():
    with pytest.raises(ValidationError, match="timezone-aware"):
        price(received_timestamp=NAIVE)


def test_reference_price_rejects_unknown_value_kind_and_extra_fields():
    with pytest.raises(ValidationError):
        price(value_kind="vwap")
    with pytest.raises(ValidationError):
        price(unexpected_field=1)


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity"])
def test_reference_price_rejects_non_positive_or_non_finite_prices(value):
    with pytest.raises(ValidationError):
        price(price=Decimal(value))


def test_reference_feed_diagnostic_requires_event_type_and_utc_timestamp():
    diagnostic = ReferenceFeedDiagnostic(
        event_type="stale_price", detail="too old", payload={"raw": "x"}, observed_at=NOW
    )
    assert diagnostic.event_type == "stale_price"
    assert diagnostic.payload == {"raw": "x"}

    with pytest.raises(ValidationError):
        ReferenceFeedDiagnostic(event_type="stale_price", payload={}, observed_at=NAIVE)


def test_reference_feed_availability_reports_unavailable_with_reason():
    status = ReferenceFeedAvailability(available=False, reason="credentials are not configured", since=NOW)

    assert status.available is False
    assert status.reason == "credentials are not configured"
    assert status.since == NOW

    with pytest.raises(ValidationError):
        ReferenceFeedAvailability(available=False, since=NAIVE)


def test_symbol_map_matches_fixture_and_supported_assets():
    assert REFERENCE_SYMBOL_MAP == fixture("symbol_map.json")
    assert set(REFERENCE_SYMBOL_MAP) == set(AppConfig().assets)


@pytest.mark.parametrize("symbol", ["BTC", "btc", " eth "])
def test_provider_symbol_translates_internal_assets_case_insensitively(symbol):
    assert provider_symbol(symbol) == fixture("symbol_map.json")[symbol.strip().upper()]


@pytest.mark.parametrize("symbol", ["ltcusd", "BTCUSD", "", "   ", "DOGEUSDT"])
def test_provider_symbol_rejects_symbols_outside_the_supported_map(symbol):
    with pytest.raises(ValueError, match="unsupported reference symbol"):
        provider_symbol(symbol)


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
        self.calls = []

    async def connect(self, url):
        self.calls.append(url)
        connection = self.connections.pop(0)
        if isinstance(connection, Exception):
            raise connection
        return connection


def credentials():
    return ReferenceCredentials(
        api_key=SecretStr("read-key"),
        api_secret=SecretStr("read-secret-value"),
        api_passphrase=SecretStr("read-passphrase-value"),
    )


def feed_with(websocket, **overrides):
    settings = {
        "credentials": credentials(),
        "clock": lambda: NOW,
        "reconnect_initial_seconds": 0.001,
        "reconnect_max_seconds": 0.001,
        "auth_timeout_seconds": 1,
    }
    settings.update(overrides)
    return ReferencePriceFeed(websocket, **settings)


def diagnostic_types(feed):
    return [diagnostic.event_type for diagnostic in feed.diagnostics]


@pytest.mark.asyncio
async def test_feed_authenticates_before_subscribing_and_requests_spot_and_twap_for_each_symbol():
    connection = ScriptedConnection(['{"op":"authed","rid":"a1"}'])
    feed = feed_with(ScriptedWebSocket([connection]))

    prices = [price async for price in feed.subscribe(["BTC", "ethusd"])]

    assert prices == []
    auth_frame = json.loads(connection.sent[0])
    assert auth_frame == {
        "op": "auth",
        "rid": "a1",
        "auth": {"apiKey": "read-key", "secret": "read-secret-value", "passphrase": "read-passphrase-value"},
    }
    assert json.loads(connection.sent[1]) == {
        "op": "subscribe",
        "rid": "s1",
        "subscriptions": [
            {"channel": "price.crypto", "filter": {"symbol": "btcusd"}},
            {"channel": "price.crypto.twap", "filter": {"symbol": "btcusd", "window_seconds": 60}},
            {"channel": "price.crypto", "filter": {"symbol": "ethusd"}},
            {"channel": "price.crypto.twap", "filter": {"symbol": "ethusd", "window_seconds": 60}},
        ],
    }
    assert len(connection.sent) == 2
    assert diagnostic_types(feed) == ["connection_state"]
    assert feed.availability.reason == "provider closed the connection"


@pytest.mark.asyncio
async def test_feed_does_not_subscribe_or_connect_without_credentials():
    websocket = ScriptedWebSocket([])
    reference_feed = ReferencePriceFeed(websocket, clock=lambda: NOW)

    prices = [price async for price in reference_feed.subscribe(["BTC"])]

    assert prices == []
    assert websocket.calls == []
    assert reference_feed.availability.available is False
    assert reference_feed.availability.reason == "reference feed credentials are not configured"
    assert diagnostic_types(reference_feed) == ["missing_credentials"]


@pytest.mark.asyncio
async def test_feed_rejects_symbols_outside_the_supported_map_before_connecting():
    websocket = ScriptedWebSocket([])

    with pytest.raises(ValueError, match="unsupported reference symbol"):
        [price async for price in feed_with(websocket).subscribe(["LTC"])]

    assert websocket.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_frame",
    [
        '{"op":"auth_error","rid":"a1","error":"unauthorized"}',
        '{"op":"error","rid":"a1","error":"unauthorized"}',
    ],
    ids=["auth-error-frame", "generic-error-frame"],
)
async def test_feed_reports_authentication_rejection_and_never_subscribes(error_frame):
    connection = ScriptedConnection([error_frame])
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = [price async for price in reference_feed.subscribe(["BTC"])]

    assert prices == []
    assert len(connection.sent) == 1
    assert json.loads(connection.sent[0])["op"] == "auth"
    assert reference_feed.availability.available is False
    assert reference_feed.availability.reason == "provider rejected reference feed authentication"
    assert "auth_rejected" in diagnostic_types(reference_feed)


@pytest.mark.asyncio
async def test_feed_tolerates_unknown_op_frames_during_authentication():
    connection = ScriptedConnection([
        '{"op":"pong"}',
        '{"op":"authed","rid":"a1"}',
        json.dumps(fixture("price_messages.json")[1]),
    ])
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = []
    availability_while_streaming = None
    async for item in reference_feed.subscribe(["BTC"]):
        prices.append(item)
        availability_while_streaming = reference_feed.availability

    assert [item.price for item in prices] == [Decimal("78794.15450441")]
    assert availability_while_streaming is not None
    assert availability_while_streaming.available is True
    assert "unknown_message" in diagnostic_types(reference_feed)


@pytest.mark.asyncio
async def test_feed_tolerates_non_json_noise_while_waiting_for_authentication():
    connection = ScriptedConnection(["not-json", '{"op":"authed","rid":"a1"}'])
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = [price async for price in reference_feed.subscribe(["BTC"])]

    assert prices == []
    assert len(connection.sent) == 2
    assert diagnostic_types(reference_feed) == ["connection_state", "malformed"]




def event_types(items):
    return [type(item).__name__ for item in items]


def diagnostic_of(items):
    return [item for item in items if isinstance(item, ReferenceFeedDiagnostic)]


def price_of(items):
    return [item for item in items if isinstance(item, ReferencePrice)]


def test_normalize_handles_spot_and_twap_snapshot_and_live_update_messages():
    received = NOW
    messages = fixture("price_messages.json")

    spot_snapshot = normalize_reference_messages(messages[0], received)
    assert event_types(spot_snapshot) == ["ReferencePrice", "ReferencePrice"]
    first, second = spot_snapshot
    assert first.symbol == "BTC"
    assert first.provider == "polybolt"
    assert first.source == "polybolt.ws-live-v2"
    assert first.value_kind == "spot"
    assert first.is_snapshot is True
    assert first.price == Decimal("78803.76173179")
    assert first.provider_timestamp == datetime(2026, 10, 8, 11, 59, 57, tzinfo=UTC)
    assert first.received_timestamp == received
    assert second.price == Decimal("78798.28703224")

    spot_update = normalize_reference_messages(messages[1], received)
    assert event_types(spot_update) == ["ReferencePrice"]
    assert spot_update[0].value_kind == "spot"
    assert spot_update[0].is_snapshot is False
    assert spot_update[0].price == Decimal("78794.15450441")
    assert spot_update[0].provider_timestamp == datetime(2026, 10, 8, 12, 0, 0, tzinfo=UTC)

    twap_snapshot = normalize_reference_messages(messages[2], received)
    assert event_types(twap_snapshot) == ["ReferencePrice"]
    assert twap_snapshot[0].value_kind == "twap"
    assert twap_snapshot[0].is_snapshot is True
    assert twap_snapshot[0].price == Decimal("78788.525642908795142144")

    twap_update = normalize_reference_messages(messages[3], received)
    assert event_types(twap_update) == ["ReferencePrice"]
    assert twap_update[0].value_kind == "twap"
    assert twap_update[0].is_snapshot is False
    assert twap_update[0].price == Decimal("78803.715261094101516288")


def test_normalize_accepts_iso_timestamps_and_rejects_naive_or_unparseable_ones():
    iso_update = {
        "topic": "prices.crypto",
        "type": "update",
        "payload": {"symbol": "btcusd", "timestamp": "2026-10-08T11:59:57Z", "value": "78794.15"},
    }
    accepted = normalize_reference_messages(iso_update, NOW)
    assert price_of(accepted)[0].provider_timestamp == datetime(2026, 10, 8, 11, 59, 57, tzinfo=UTC)

    naive = dict(iso_update, payload={"symbol": "btcusd", "timestamp": "2026-10-08T11:59:57", "value": "78794.15"})
    missing = {"topic": "prices.crypto", "type": "update", "payload": {"symbol": "btcusd", "value": "78794.15"}}
    unparseable = dict(iso_update, payload={"symbol": "btcusd", "timestamp": "not-a-time", "value": "78794.15"})
    for payload in (naive, missing, unparseable):
        items = normalize_reference_messages(payload, NOW)
        assert event_types(items) == ["ReferenceFeedDiagnostic"]
        assert items[0].event_type == "malformed"


@pytest.mark.parametrize(
    "value",
    ["abc", "0", "-5", "NaN", "Infinity", "1e400", "1" + "0" * 400, 1e400, True, None, {"v": "1"}, ["1"]],
    ids=["letters", "zero", "negative", "nan", "infinity", "float-overflow", "huge-digit-string", "float-inf", "bool", "none", "dict", "list"],
)
def test_normalize_rejects_invalid_update_values_as_malformed(value):
    payload = {"topic": "prices.crypto", "type": "update", "payload": {"symbol": "btcusd", "timestamp": 1791460800000, "value": value}}

    items = normalize_reference_messages(payload, NOW)

    assert event_types(items) == ["ReferenceFeedDiagnostic"]
    assert items[0].event_type == "malformed"


def test_normalize_marks_broken_snapshot_messages_as_malformed_without_partial_prices():
    base = {"topic": "prices.crypto", "type": "subscribe", "payload": {"symbol": "btcusd"}}
    broken_payloads = [
        {"symbol": "btcusd", "data": []},
        {"symbol": "btcusd", "data": "not-a-list"},
        {"symbol": "btcusd", "data": ["oops"]},
        {"symbol": "btcusd", "data": [{"timestamp": 1791460797000, "value": "78803.76"}]},
        {"symbol": "btcusd", "data": [{"timestamp": 1791460797000, "value": "oops"}, {"timestamp": 1791460798000, "value": "78803.76"}]},
    ]
    broken_payloads[3]["data"][0].pop("value")
    for body in broken_payloads:
        items = normalize_reference_messages(dict(base, payload=body), NOW)
        assert event_types(items) == ["ReferenceFeedDiagnostic"], body
        assert items[0].event_type == "malformed"


@pytest.mark.parametrize(
    ("payload", "expected_type"),
    [
        ("just a string", "malformed"),
        (42, "malformed"),
        (None, "malformed"),
        ({"event_type": "book"}, "malformed"),
        ({"topic": "prices.equity", "type": "update", "payload": {"symbol": "aapl", "timestamp": 1, "value": "1"}}, "unknown_message"),
        ({"topic": "prices.crypto", "type": "ack", "payload": {"symbol": "btcusd"}}, "unknown_message"),
        ({"topic": 42, "type": "update", "payload": {"symbol": "btcusd"}}, "unknown_message"),
        ({"topic": "prices.crypto", "type": "update", "payload": "nope"}, "malformed"),
        ({"topic": "prices.crypto", "type": "update", "payload": {"symbol": 42, "timestamp": 1791460800000, "value": "1"}}, "malformed"),
        ({"topic": "prices.crypto", "type": "update", "payload": {"symbol": "ltcusd", "timestamp": 1791460800000, "value": "1"}}, "unknown_message"),
        ({"op": "subscribed", "rid": "s1"}, "unknown_message"),
        ({"topic": "prices.crypto", "type": {"a": 1}, "payload": {"symbol": "btcusd"}}, "unknown_message"),
        ({"topic": "prices.crypto", "type": ["update"], "payload": {"symbol": "btcusd"}}, "unknown_message"),
        ({"topic": "prices.crypto", "type": "update", "payload": {"symbol": "btcusd", "timestamp": "²", "value": "1"}}, "malformed"),
        ({"topic": "prices.crypto", "type": "update", "payload": {"symbol": "btcusd", "timestamp": "9" * 5000, "value": "1"}}, "malformed"),
        ({"topic": "prices.crypto", "type": "update", "payload": {"symbol": "btcusd", "timestamp": "9999-12-31T23:59:59-01:00", "value": "1"}}, "malformed"),
    ],
    ids=["string-frame", "number-frame", "null-frame", "dict-without-envelope", "equity-topic", "unknown-type", "non-string-topic", "payload-not-dict", "non-string-symbol", "unsupported-symbol", "control-ack", "non-string-type-dict", "non-string-type-list", "superscript-timestamp", "huge-digit-timestamp", "iso-timestamp-overflow"],
)
def test_normalize_marks_unusable_messages_with_retained_diagnostics(payload, expected_type):
    items = normalize_reference_messages(payload, NOW)

    assert event_types(items) == ["ReferenceFeedDiagnostic"]
    assert items[0].event_type == expected_type
    assert items[0].observed_at == NOW


def test_normalize_marks_a_provider_error_control_frame_as_provider_error():
    items = normalize_reference_messages(fixture("provider_error.json"), NOW)

    assert event_types(items) == ["ReferenceFeedDiagnostic"]
    assert items[0].event_type == "provider_error"
    assert "subscription rejected" in items[0].payload["message"]


def test_normalize_reports_dropped_messages_alongside_the_price():
    payload = {
        "topic": "prices.crypto",
        "type": "update",
        "timestamp": 1791460800000,
        "seq": 9,
        "dropped": 3,
        "payload": {"symbol": "btcusd", "timestamp": 1791460800000, "value": "78794.15"},
    }

    items = normalize_reference_messages(payload, NOW)

    assert event_types(items) == ["ReferencePrice", "ReferenceFeedDiagnostic"]
    assert items[1].event_type == "dropped_messages"
    assert items[1].detail == "provider dropped 3 messages"


def test_normalize_flattens_a_batched_array_frame_into_individual_messages():
    items = normalize_reference_messages(fixture("price_messages.json")[:2], NOW)

    assert event_types(items) == ["ReferencePrice"] * 3
    assert [item.is_snapshot for item in items] == [True, True, False]
    assert [item.value_kind for item in items] == ["spot", "spot", "spot"]


async def collect(feed, symbols):
    return [price async for price in feed.subscribe(symbols)]


@pytest.mark.asyncio
async def test_feed_streams_snapshot_and_live_prices_with_availability_during_iteration():
    messages = fixture("price_messages.json")
    connection = ScriptedConnection(['{"op":"authed","rid":"a1"}', *(json.dumps(message) for message in messages)])
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = []
    availability_after_first_price = None
    async for price in reference_feed.subscribe(["BTC"]):
        if availability_after_first_price is None:
            availability_after_first_price = reference_feed.availability
        prices.append(price)

    assert len(prices) == 5
    assert [price.is_snapshot for price in prices] == [True, True, False, True, False]
    assert [price.value_kind for price in prices] == ["spot", "spot", "spot", "twap", "twap"]
    assert prices[2].price == Decimal("78794.15450441")
    assert availability_after_first_price.available is True
    assert availability_after_first_price.reason is None
    assert diagnostic_types(reference_feed) == ["connection_state"]


@pytest.mark.asyncio
async def test_feed_rejects_a_stale_price_and_retains_a_diagnostic_event():
    stale = {
        "topic": "prices.crypto",
        "type": "update",
        "timestamp": 1791460741000,
        "payload": {"symbol": "btcusd", "timestamp": 1791460741000, "value": "70000.5"},
    }
    fresh = fixture("price_messages.json")[1]
    connection = ScriptedConnection(
        ['{"op":"authed","rid":"a1"}', json.dumps(stale), json.dumps(fresh)]
    )
    reference_feed = feed_with(ScriptedWebSocket([connection]), max_price_age_seconds=30)

    prices = await collect(reference_feed, ["BTC"])

    assert [price.price for price in prices] == [Decimal("78794.15450441")]
    stale_diagnostics = [d for d in reference_feed.diagnostics if d.event_type == "stale_price"]
    assert len(stale_diagnostics) == 1
    assert stale_diagnostics[0].payload["price"] == "70000.5"
    assert "60" in stale_diagnostics[0].detail


@pytest.mark.asyncio
async def test_feed_rejects_an_out_of_order_price_and_keeps_newer_ones():
    base = {"topic": "prices.crypto", "type": "update", "payload": {"symbol": "btcusd", "value": "78000.5"}}
    first = dict(base, payload=dict(base["payload"], timestamp=1791460800000))
    regression = dict(base, payload=dict(base["payload"], timestamp=1791460799000))
    later = dict(base, payload=dict(base["payload"], timestamp=1791460801000))
    connection = ScriptedConnection(
        ['{"op":"authed","rid":"a1"}', json.dumps(first), json.dumps(regression), json.dumps(later)]
    )
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = await collect(reference_feed, ["BTC"])

    assert [price.price for price in prices] == [Decimal("78000.5"), Decimal("78000.5")]
    assert [price.provider_timestamp for price in prices] == [
        datetime(2026, 10, 8, 12, 0, 0, tzinfo=UTC),
        datetime(2026, 10, 8, 12, 0, 1, tzinfo=UTC),
    ]
    out_of_order = [d for d in reference_feed.diagnostics if d.event_type == "out_of_order_price"]
    assert len(out_of_order) == 1
    assert out_of_order[0].payload["symbol"] == "BTC"


@pytest.mark.asyncio
async def test_feed_rejects_a_future_dated_price_so_genuine_prices_are_not_wedged():
    future = {
        "topic": "prices.crypto",
        "type": "update",
        "payload": {"symbol": "btcusd", "timestamp": 32503680000000, "value": "78794.15"},
    }
    genuine = fixture("price_messages.json")[1]
    connection = ScriptedConnection(
        ['{"op":"authed","rid":"a1"}', json.dumps(future), json.dumps(genuine)]
    )
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = await collect(reference_feed, ["BTC"])

    assert [price.price for price in prices] == [Decimal("78794.15450441")]
    future_diagnostics = [d for d in reference_feed.diagnostics if d.event_type == "future_price"]
    assert len(future_diagnostics) == 1
    assert "3000" in future_diagnostics[0].payload["provider_timestamp"]
    assert not any(d.event_type in {"stale_price", "out_of_order_price"} for d in reference_feed.diagnostics)


@pytest.mark.asyncio
async def test_feed_retains_a_provider_error_and_keeps_streaming_prices():
    error = fixture("provider_error.json")
    fresh = fixture("price_messages.json")[1]
    connection = ScriptedConnection(
        ['{"op":"authed","rid":"a1"}', json.dumps(error), json.dumps(fresh)]
    )
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = await collect(reference_feed, ["BTC"])

    assert [price.price for price in prices] == [Decimal("78794.15450441")]
    errors = [d for d in reference_feed.diagnostics if d.event_type == "provider_error"]
    assert len(errors) == 1
    assert errors[0].payload["rid"] == "s1"


@pytest.mark.asyncio
async def test_feed_downgrades_availability_after_a_post_auth_subscription_error():
    error = fixture("provider_error.json")
    fresh = fixture("price_messages.json")[1]
    connection = ScriptedConnection(
        ['{"op":"authed","rid":"a1"}', json.dumps(error), json.dumps(fresh)]
    )
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = []
    availability_with_price = None
    async for item in reference_feed.subscribe(["BTC"]):
        prices.append(item)
        availability_with_price = reference_feed.availability

    assert [item.price for item in prices] == [Decimal("78794.15450441")]
    assert availability_with_price is not None
    assert availability_with_price.available is False
    assert availability_with_price.reason == "provider reported an error"
    assert any(d.event_type == "provider_error" for d in reference_feed.diagnostics)


@pytest.mark.asyncio
async def test_feed_redacts_secrets_in_retained_diagnostics_and_repr():
    error = fixture("provider_error.json")
    connection = ScriptedConnection(['{"op":"authed","rid":"a1"}', json.dumps(error)])
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    await collect(reference_feed, ["BTC"])

    assert error["message"] == "subscription rejected for read-secret-value"
    errors = [d for d in reference_feed.diagnostics if d.event_type == "provider_error"]
    assert errors[0].payload["message"] == "subscription rejected for [redacted]"
    for secret in ("read-key", "read-secret-value", "read-passphrase-value"):
        assert secret not in repr(reference_feed)
        assert all(secret not in repr(diagnostic) for diagnostic in reference_feed.diagnostics)
    assert "read-secret-value" not in repr(reference_feed.availability)


def test_record_redacts_detail_even_when_payload_redaction_overflows_recursion():
    nested: dict = {}
    cursor = nested
    for _ in range(500):
        cursor["n"] = {}
        cursor = cursor["n"]

    reference_feed = feed_with(ScriptedWebSocket([]))
    original_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(250)
    try:
        reference_feed._record(ReferenceFeedDiagnostic(
            event_type="deep_payload",
            detail="failure with read-secret-value",
            payload=nested,
            observed_at=NOW,
        ))
    finally:
        sys.setrecursionlimit(original_limit)

    retained = reference_feed.diagnostics[-1]
    assert retained.payload == {"error": "diagnostic payload omitted: nesting too deep"}
    assert retained.detail == "failure with [redacted]"
    assert "read-secret-value" not in repr(retained)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hostile_frame", "expected_type"),
    [
        (b"\xff\xfe not utf8", "malformed"),
        ("9" * 5000, "malformed"),
        ("[" * 5000 + "]" * 5000, "malformed"),
        ("42", "malformed"),
        ('{"event_type":"book"}', "malformed"),
        ('{"a":' * 400 + "1" + "}" * 400, "malformed"),
        ('{"topic":42,"type":"update","payload":{}}', "unknown_message"),
        ('{"op":"mystery","rid":"s1"}', "unknown_message"),
        ('{"topic":"prices.crypto","type":{"a":1},"payload":{"symbol":"btcusd","timestamp":1791460800000,"value":"78794.15"}}', "unknown_message"),
        ('{"topic":"prices.crypto","type":["update"],"payload":{"symbol":"btcusd","timestamp":1791460800000,"value":"78794.15"}}', "unknown_message"),
        ('{"topic":"prices.crypto","type":"update","payload":{"symbol":"btcusd","timestamp":"\u00b2","value":"78794.15"}}', "malformed"),
        ('{"topic":"prices.crypto","type":"update","payload":{"symbol":"btcusd","timestamp":"' + "9" * 5000 + '","value":"78794.15"}}', "malformed"),
        ('{"topic":"prices.crypto","type":"update","payload":{"symbol":"btcusd","timestamp":"9999-12-31T23:59:59-01:00","value":"78794.15"}}', "malformed"),
    ],
    ids=["invalid-utf8", "huge-int", "deep-list", "json-number", "junk-dict", "deep-dict", "non-string-topic", "mystery-op", "dict-type", "list-type", "superscript-timestamp", "huge-digit-timestamp", "iso-overflow-timestamp"],
)
async def test_feed_survives_hostile_frames_and_keeps_streaming(hostile_frame, expected_type):
    fresh = json.dumps(fixture("price_messages.json")[1])
    connection = ScriptedConnection(['{"op":"authed","rid":"a1"}', hostile_frame, fresh])
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = await collect(reference_feed, ["BTC"])

    assert [price.price for price in prices] == [Decimal("78794.15450441")]
    assert expected_type in diagnostic_types(reference_feed)


@pytest.mark.asyncio
async def test_feed_reconnects_reauthenticates_and_resubscribes():
    first = ScriptedConnection(['{"op":"authed","rid":"a1"}'], error=ConnectionError("dropped"))
    second = ScriptedConnection(['{"op":"authed","rid":"a1"}', json.dumps(fixture("price_messages.json")[1])])
    websocket = ScriptedWebSocket([first, second])
    reference_feed = feed_with(websocket)

    prices = []
    availability_after_reconnect = None
    async for price in reference_feed.subscribe(["BTC"]):
        prices.append(price)
        availability_after_reconnect = reference_feed.availability

    assert [price.price for price in prices] == [Decimal("78794.15450441")]
    assert websocket.calls == [REFERENCE_WS_URL, REFERENCE_WS_URL]
    for connection in (first, second):
        assert [json.loads(frame)["op"] for frame in connection.sent] == ["auth", "subscribe"]
    assert availability_after_reconnect.available is True
    disconnected = [d for d in reference_feed.diagnostics if d.event_type == "connection_state" and d.payload.get("state") == "disconnected"]
    assert len(disconnected) == 1
    assert disconnected[0].detail == "dropped"


@pytest.mark.asyncio
async def test_feed_resets_the_ordering_gate_on_a_fresh_connection():
    replay = {
        "topic": "prices.crypto",
        "type": "subscribe",
        "payload": {"symbol": "btcusd", "data": [{"timestamp": 1791460799000, "value": "78800.5"}]},
    }
    first = ScriptedConnection(
        ['{"op":"authed","rid":"a1"}', json.dumps(fixture("price_messages.json")[1])],
        error=ConnectionError("dropped"),
    )
    second = ScriptedConnection(['{"op":"authed","rid":"a1"}', json.dumps(replay)])
    websocket = ScriptedWebSocket([first, second])
    reference_feed = feed_with(websocket)

    prices = await collect(reference_feed, ["BTC"])

    assert [price.price for price in prices] == [Decimal("78794.15450441"), Decimal("78800.5")]
    assert [price.provider_timestamp for price in prices] == [
        datetime(2026, 10, 8, 12, 0, 0, tzinfo=UTC),
        datetime(2026, 10, 8, 11, 59, 59, tzinfo=UTC),
    ]
    assert not any(d.event_type == "out_of_order_price" for d in reference_feed.diagnostics)
    assert websocket.calls == [REFERENCE_WS_URL, REFERENCE_WS_URL]


@pytest.mark.asyncio
async def test_feed_detects_a_stalled_connection_via_heartbeat_and_read_timeout():
    class StalledConnection(ScriptedConnection):
        async def recv(self):
            if self.messages:
                return self.messages.pop(0)
            await asyncio.sleep(1.0)
            raise StopAsyncIteration

    stalled = StalledConnection(['{"op":"authed","rid":"a1"}'])
    recovered = ScriptedConnection(
        ['{"op":"authed","rid":"a1"}', json.dumps(fixture("price_messages.json")[1])]
    )
    websocket = ScriptedWebSocket([stalled, recovered])
    reference_feed = feed_with(websocket, heartbeat_seconds=0.01, read_timeout_seconds=0.05)

    prices = await collect(reference_feed, ["BTC"])

    assert [price.price for price in prices] == [Decimal("78794.15450441")]
    assert "PING" in stalled.sent
    assert websocket.calls == [REFERENCE_WS_URL, REFERENCE_WS_URL]
    read_timeouts = [
        d for d in reference_feed.diagnostics
        if d.event_type == "connection_state"
        and d.payload.get("state") == "disconnected"
        and d.detail == "no data received before read timeout"
    ]
    assert len(read_timeouts) == 1


@pytest.mark.asyncio
async def test_feed_reports_a_hanging_authentication_timeout_as_unavailable():
    class HangingConnection(ScriptedConnection):
        async def recv(self):
            await asyncio.sleep(30)

    connection = HangingConnection([])
    reference_feed = feed_with(ScriptedWebSocket([connection]), auth_timeout_seconds=0.01)

    prices = await collect(reference_feed, ["BTC"])

    assert prices == []
    assert [json.loads(frame)["op"] for frame in connection.sent] == ["auth"]
    assert reference_feed.availability.available is False
    assert reference_feed.availability.reason == "authentication was not confirmed before timeout"
    assert "connection_state" in diagnostic_types(reference_feed)


@pytest.mark.asyncio
async def test_feed_auth_timeout_covers_trickling_junk_frames():
    class TricklingConnection(ScriptedConnection):
        async def recv(self):
            if self.messages:
                await asyncio.sleep(0.006)
                return self.messages.pop(0)
            return await super().recv()

    connection = TricklingConnection(["junk-frame"] * 30)
    reference_feed = feed_with(ScriptedWebSocket([connection]), auth_timeout_seconds=0.05)

    prices = await collect(reference_feed, ["BTC"])

    assert prices == []
    assert reference_feed.availability.available is False
    assert reference_feed.availability.reason == "authentication was not confirmed before timeout"


@pytest.mark.asyncio
async def test_feed_reports_a_connection_closed_before_authentication_as_unavailable():
    connection = ScriptedConnection([])
    reference_feed = feed_with(ScriptedWebSocket([connection]))

    prices = await collect(reference_feed, ["BTC"])

    assert prices == []
    assert [json.loads(frame)["op"] for frame in connection.sent] == ["auth"]
    assert reference_feed.availability.available is False
    assert reference_feed.availability.reason == "connection closed before authentication completed"


@pytest.mark.asyncio
async def test_unavailable_reference_feed_does_not_stop_public_book_collection():
    from prediction_engine.venues.polymarket import Market, MarketFeed

    book = {
        "event_type": "book",
        "market": "condition-1",
        "asset_id": "yes-token",
        "timestamp": "1782753357257",
        "bids": [{"price": "0.48", "size": "10"}],
        "asks": [{"price": "0.52", "size": "12"}],
    }
    market = Market(
        market_id="m", token_ids=["yes-token", "no-token"], outcomes=["Up", "Down"],
        title="BTC", rules="r", resolution_source="s", tick_size="0.01", minimum_size="1", status="open",
    )
    market_feed = MarketFeed(
        ScriptedWebSocket([ScriptedConnection([json.dumps(book)])]),
        reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001,
    )
    reference_feed = ReferencePriceFeed(ScriptedWebSocket([]), clock=lambda: NOW)

    async def drain_market():
        return [event async for event in market_feed.subscribe([market])]

    market_events, reference_prices = await asyncio.gather(drain_market(), collect(reference_feed, ["BTC"]))

    assert [event.event_type for event in market_events] == ["connection_state", "book_snapshot"]
    assert reference_prices == []
    assert reference_feed.availability.available is False
    assert reference_feed.availability.reason == "reference feed credentials are not configured"


def test_credentials_from_settings_requires_the_full_read_only_triple():
    from prediction_engine.config import ReferenceFeedSettings

    complete = credentials_from_settings(
        ReferenceFeedSettings(api_key="k", api_secret="s", api_passphrase="p")
    )
    assert complete is not None
    assert complete.api_key.get_secret_value() == "k"
    assert complete.api_secret.get_secret_value() == "s"
    assert complete.api_passphrase.get_secret_value() == "p"
    assert credentials_from_settings(ReferenceFeedSettings(api_key="k")) is None
    assert credentials_from_settings(ReferenceFeedSettings()) is None


@pytest.mark.asyncio
async def test_feed_rejects_an_empty_symbol_list_before_connecting():
    websocket = ScriptedWebSocket([])

    with pytest.raises(ValueError, match="at least one reference symbol"):
        [price async for price in feed_with(websocket).subscribe([])]

    assert websocket.calls == []
