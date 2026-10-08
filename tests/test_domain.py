from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from prediction_engine.domain import (
    ApplyResult,
    BookDelta,
    BookSnapshot,
    BookState,
    FeeSchedule,
    Fill,
    Market,
    MarketEvent,
    Opportunity,
    OrderIntent,
    Position,
    StrategyRun,
)


def test_snapshot_sorts_bids_descending_and_asks_ascending():
    snapshot = BookSnapshot(
        token_id="yes-token",
        sequence=10,
        bids={"0.40": "2", "0.60": "1"},
        asks={"0.70": "3", "0.65": "4"},
    )
    assert list(snapshot.bids) == [Decimal("0.60"), Decimal("0.40")]
    assert list(snapshot.asks) == [Decimal("0.65"), Decimal("0.70")]


@pytest.mark.parametrize("price", ["-0.01", "1.01"])
def test_snapshot_rejects_prices_outside_binary_probability_range(price):
    with pytest.raises(ValidationError):
        BookSnapshot(token_id="yes", sequence=1, bids={price: "1"})


@pytest.mark.parametrize("price", ["-0.01", "1.01"])
def test_delta_rejects_prices_outside_binary_probability_range(price):
    with pytest.raises(ValidationError):
        BookDelta(token_id="yes", sequence=1, side="bid", price=price, size="1")


@pytest.mark.parametrize("price", ["0", "1"])
def test_book_prices_accept_binary_probability_boundaries(price):
    snapshot = BookSnapshot(token_id="yes", sequence=1, bids={price: "1"})
    delta = BookDelta(token_id="yes", sequence=2, side="ask", price=price, size="1")
    assert list(snapshot.bids) == [Decimal(price)]
    assert delta.price == Decimal(price)


def test_snapshot_delta_update_and_zero_size_deletion():
    state = BookState()
    state.apply_snapshot(BookSnapshot(token_id="yes", sequence=4, bids={"0.4": "2"}, asks={"0.6": "3"}))
    assert state.apply_delta(BookDelta(token_id="yes", sequence=5, side="bid", price="0.5", size="7")) is ApplyResult.APPLIED
    assert state.bids[Decimal("0.5")] == Decimal(7)
    assert state.apply_delta(BookDelta(token_id="yes", sequence=6, side="ask", price="0.6", size="0")) is ApplyResult.APPLIED
    assert Decimal("0.6") not in state.asks


def test_duplicate_delta_is_reported_without_reapplying():
    state = BookState()
    state.apply_snapshot(BookSnapshot(token_id="yes", sequence=4))
    delta = BookDelta(token_id="yes", sequence=5, side="bid", price="0.4", size="2")
    assert state.apply_delta(delta) is ApplyResult.APPLIED
    assert state.apply_delta(delta) is ApplyResult.DUPLICATE
    assert state.bids[Decimal("0.4")] == Decimal(2)


def test_sequence_gap_or_token_mismatch_requires_resync():
    state = BookState()
    state.apply_snapshot(BookSnapshot(token_id="yes", sequence=4))
    gap = BookDelta(token_id="yes", sequence=6, side="bid", price="0.4", size="2")
    mismatch = BookDelta(token_id="no", sequence=5, side="bid", price="0.4", size="2")
    assert state.apply_delta(gap) is ApplyResult.RESYNC_REQUIRED
    assert state.apply_delta(mismatch) is ApplyResult.RESYNC_REQUIRED
    assert state.sequence == 4


@pytest.mark.parametrize("size", ["-1", "NaN", "Infinity"])
def test_book_rejects_impossible_sizes(size):
    with pytest.raises(ValidationError):
        BookDelta(token_id="yes", sequence=5, side="bid", price="0.4", size=size)


def test_utc_timestamps_normalize_and_unknown_provider_fields_stay_raw():
    event = MarketEvent(
        event_type="trade",
        raw_payload={"price": "0.5", "new_provider_field": {"x": 1}},
        provider_timestamp="2026-10-08T12:00:00+02:00",
        received_timestamp="2026-10-08T10:00:01Z",
        source="public-ws",
        schema_version="1",
        sequence=7,
        event_id="evt-7",
    )
    assert event.provider_timestamp == datetime(2026, 10, 8, 10, tzinfo=UTC)
    assert event.raw_payload["new_provider_field"] == {"x": 1}
    with pytest.raises(ValidationError):
        MarketEvent(event_type="trade", raw_payload={}, source="feed")
    with pytest.raises(ValidationError):
        MarketEvent.model_validate({
            "event_type": "trade", "raw_payload": {},
            "provider_timestamp": "2026-10-08T10:00:00Z", "received_timestamp": "2026-10-08T10:00:01Z",
            "source": "feed", "schema_version": "1", "vendor_extension": True,
        })
    with pytest.raises(ValidationError):
        MarketEvent(event_type="trade", raw_payload={}, provider_timestamp="2026-10-08T10:00:00", received_timestamp="2026-10-08T10:00:01Z", source="feed", schema_version="1")


def test_market_requires_binary_outcomes_and_preserves_rules_and_fee_metadata():
    market = Market(
        market_id="m1", token_ids=["yes", "no"], outcomes=["Yes", "No"], title="BTC up",
        rules="Pays one unit to winning outcome", resolution_source="Chainlink BTC/USD",
        tick_size="0.01", minimum_size="1", fee_schedule=FeeSchedule(rate="0.02", formula="rate * price * size"),
        status="open",
    )
    assert market.rules.startswith("Pays one")
    assert market.fee_schedule.rate == Decimal("0.02")
    with pytest.raises(ValidationError):
        Market(market_id="m1", token_ids=["yes"], outcomes=["Yes"], title="bad", rules="", resolution_source="x", tick_size="0.01", minimum_size="1", status="open")


@pytest.mark.parametrize("price", ["-0.01", "1.01"])
def test_market_rejects_tick_size_outside_binary_price_range(price):
    with pytest.raises(ValidationError):
        Market(market_id="m1", token_ids=["yes", "no"], outcomes=["Yes", "No"], title="market", rules="rules", resolution_source="source", tick_size=price, minimum_size="1", status="open")


def test_market_accepts_maximum_tick_size_boundary():
    market = Market(market_id="m1", token_ids=["yes", "no"], outcomes=["Yes", "No"], title="market", rules="rules", resolution_source="source", tick_size="1", minimum_size="1", status="open")
    assert market.tick_size == Decimal(1)


def test_remaining_domain_contracts_use_decimal_and_utc_time():
    now = datetime(2026, 10, 8, 12, tzinfo=UTC)
    opportunity = Opportunity(opportunity_id="o1", market_id="m1", strategy="complete-set", observed_at=now, gross_edge="0.1", net_edge="0.08", size="2", causal_event_id="evt-1")
    intent = OrderIntent(intent_id="i1", market_id="m1", token_id="yes", outcome="Yes", side="buy", quantity="2", limit_price="0.5", decision_at=now, expires_at=now)
    fill = Fill(fill_id="f1", intent_id="i1", market_id="m1", token_id="yes", quantity="1", price="0.5", fee="0.01", filled_at=now)
    position = Position(position_id="p1", market_id="m1", token_id="yes", outcome="Yes", quantity="1", cost_basis="0.51", updated_at=now)
    run = StrategyRun(run_id="r1", strategy="complete-set", strategy_version="1", started_at=now, bankroll="50", status="running")
    assert opportunity.net_edge == Decimal("0.08")
    assert intent.limit_price == fill.price == Decimal("0.5")
    assert position.cost_basis == Decimal("0.51") and run.bankroll == Decimal(50)
    assert Opportunity(opportunity_id="o2", market_id="m1", strategy="benchmark", observed_at=now, gross_edge="-0.1", net_edge="-0.2", size="0", causal_event_id="evt").net_edge == Decimal("-0.2")
    with pytest.raises(ValidationError):
        Opportunity(opportunity_id="bad", market_id="m1", strategy="x", observed_at=now, gross_edge="NaN", net_edge="0", size="1", causal_event_id="evt")


@pytest.mark.parametrize("price", ["-0.01", "1.01"])
def test_order_intent_rejects_limit_prices_outside_binary_probability_range(price):
    now = datetime(2026, 10, 8, 12, tzinfo=UTC)
    with pytest.raises(ValidationError):
        OrderIntent(intent_id="i1", market_id="m1", token_id="yes", outcome="Yes", side="buy", quantity="1", limit_price=price, decision_at=now, expires_at=now)


@pytest.mark.parametrize("price", ["0", "1"])
def test_order_intent_accepts_binary_probability_price_boundaries(price):
    now = datetime(2026, 10, 8, 12, tzinfo=UTC)
    intent = OrderIntent(intent_id="i1", market_id="m1", token_id="yes", outcome="Yes", side="buy", quantity="1", limit_price=price, decision_at=now, expires_at=now)
    assert intent.limit_price == Decimal(price)


@pytest.mark.parametrize("price", ["-0.01", "1.01"])
def test_fill_rejects_prices_outside_binary_probability_range(price):
    now = datetime(2026, 10, 8, 12, tzinfo=UTC)
    with pytest.raises(ValidationError):
        Fill(fill_id="f1", intent_id="i1", market_id="m1", token_id="yes", quantity="1", price=price, fee="0", filled_at=now)


@pytest.mark.parametrize("price", ["0", "1"])
def test_fill_accepts_binary_probability_price_boundaries(price):
    now = datetime(2026, 10, 8, 12, tzinfo=UTC)
    fill = Fill(fill_id="f1", intent_id="i1", market_id="m1", token_id="yes", quantity="1", price=price, fee="0", filled_at=now)
    assert fill.price == Decimal(price)
