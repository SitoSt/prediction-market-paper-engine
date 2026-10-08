from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from prediction_engine.config import RiskLimits
from prediction_engine.domain import (
    BookSnapshot,
    FeeSchedule,
    Market,
    OrderIntent,
    ReferencePrice,
)
from prediction_engine.risk import (
    BookObservation,
    PortfolioSnapshot,
    RiskDecision,
    RiskEngine,
    RiskReason,
)


@pytest.fixture
def now():
    return datetime(2026, 10, 8, 12, tzinfo=UTC)


def make_market(**overrides):
    fields = {
        "market_id": "market-1", "token_ids": ["yes-token", "no-token"], "outcomes": ["Yes", "No"],
        "title": "BTC up or down", "rules": "Resolves Yes when the close is above the open",
        "resolution_source": "Chainlink BTC/USD", "tick_size": "0.01", "minimum_size": "1",
        "fee_schedule": FeeSchedule(
            rate="0.025", formula="shares * rate * p * (1-p)", metadata={"version": "provider:250"},
        ),
        "status": "open", "asset": "BTC",
    }
    fields.update(overrides)
    return Market(**fields)


def make_intent(now, **overrides):
    fields = {
        "intent_id": "intent-1", "market_id": "market-1", "token_id": "yes-token", "outcome": "Yes",
        "side": "buy", "quantity": "10", "limit_price": "0.50", "decision_at": now,
        "expires_at": now + timedelta(seconds=30),
        "risk_constraints": {"net_edge": Decimal("0.05")},
    }
    fields.update(overrides)
    return OrderIntent(**fields)


def make_book(now, **overrides):
    fields = {
        "market_id": "market-1", "token_id": "yes-token",
        "snapshot": BookSnapshot(token_id="yes-token", sequence=1, bids={"0.41": "100"}, asks={"0.45": "100"}),
        "provider_timestamp": now - timedelta(seconds=1),
        "received_timestamp": now - timedelta(seconds=1),
        "connected": True, "synchronized": True,
    }
    fields.update(overrides)
    return BookObservation(**fields)


def make_portfolio(**overrides):
    fields = {
        "market_exposure_eur": {}, "total_exposure_eur": Decimal(0), "daily_loss_eur": Decimal(0),
        "peak_equity_eur": Decimal(50), "equity_eur": Decimal(50), "eur_per_quote": Decimal(1),
    }
    fields.update(overrides)
    return PortfolioSnapshot(**fields)


def make_engine(**limit_overrides):
    return RiskEngine(limits=RiskLimits(**limit_overrides), latency_ms=500)


def rejection(decision):
    assert decision.allowed is False
    assert decision.reason is not None
    return decision.reason


def test_decision_requires_a_reason_only_when_rejected(now):
    allowed = RiskDecision(intent_id="i1", market_id="m1", allowed=True, evaluated_at=now)
    assert allowed.reason is None and allowed.tripped_by is None
    with pytest.raises(ValidationError):
        RiskDecision(intent_id="i1", market_id="m1", allowed=True, reason=RiskReason.UNKNOWN_FEE, evaluated_at=now)
    with pytest.raises(ValidationError):
        RiskDecision(intent_id="i1", market_id="m1", allowed=False, evaluated_at=now)


def test_valid_intent_is_allowed_without_a_reason(now):
    decision = make_engine().evaluate(make_intent(now), make_market(), make_book(now), make_portfolio(), now)
    assert decision.allowed is True
    assert decision.reason is None
    assert decision.tripped_by is None
    assert decision.intent_id == "intent-1"
    assert decision.market_id == "market-1"
    assert decision.evaluated_at == now


def test_identical_inputs_produce_identical_decisions(now):
    engine = make_engine()
    args = (make_intent(now), make_market(), make_book(now), make_portfolio(), now)
    assert engine.evaluate(*args) == engine.evaluate(*args)


def test_tripped_kill_switch_blocks_intents_until_a_new_run_creates_a_new_engine(now):
    engine = make_engine()
    engine.trip(RiskReason.FEED_DISCONNECTED)

    decision = engine.evaluate(make_intent(now), make_market(), make_book(now), make_portfolio(), now)
    assert rejection(decision) is RiskReason.KILL_SWITCH_TRIPPED
    assert decision.tripped_by is RiskReason.FEED_DISCONNECTED
    assert engine.tripped is RiskReason.FEED_DISCONNECTED

    new_run_engine = make_engine()
    assert new_run_engine.evaluate(make_intent(now), make_market(), make_book(now), make_portfolio(), now).allowed is True


def test_first_trip_reason_is_kept_for_the_run(now):
    engine = make_engine()
    engine.trip(RiskReason.FEED_DISCONNECTED)
    engine.trip(RiskReason.UNKNOWN_FEE)
    assert engine.tripped is RiskReason.FEED_DISCONNECTED


def test_daily_loss_at_limit_trips_circuit_breaker_and_blocks_later_intents(now):
    engine = make_engine()
    portfolio = make_portfolio(daily_loss_eur=Decimal(5))

    decision = engine.evaluate(make_intent(now), make_market(), make_book(now), portfolio, now)
    assert rejection(decision) is RiskReason.DAILY_LOSS_EXCEEDED
    assert decision.tripped_by is RiskReason.DAILY_LOSS_EXCEEDED
    assert engine.tripped is RiskReason.DAILY_LOSS_EXCEEDED

    later = engine.evaluate(make_intent(now), make_market(), make_book(now), portfolio, now)
    assert rejection(later) is RiskReason.KILL_SWITCH_TRIPPED
    assert later.tripped_by is RiskReason.DAILY_LOSS_EXCEEDED


def test_daily_loss_below_limit_allows(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now),
        make_portfolio(daily_loss_eur=Decimal("4.99")), now,
    )
    assert decision.allowed is True


def test_drawdown_at_limit_trips_circuit_breaker(now):
    engine = make_engine()
    decision = engine.evaluate(
        make_intent(now), make_market(), make_book(now),
        make_portfolio(peak_equity_eur=Decimal(50), equity_eur=Decimal(40)), now,
    )
    assert rejection(decision) is RiskReason.DRAWDOWN_EXCEEDED
    assert decision.tripped_by is RiskReason.DRAWDOWN_EXCEEDED
    assert engine.tripped is RiskReason.DRAWDOWN_EXCEEDED


def test_drawdown_below_limit_allows(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now),
        make_portfolio(peak_equity_eur=Decimal(50), equity_eur=Decimal("40.01")), now,
    )
    assert decision.allowed is True


def test_market_without_rules_is_rejected(now):
    decision = make_engine().evaluate(make_intent(now), make_market(rules=""), make_book(now), make_portfolio(), now)
    assert rejection(decision) is RiskReason.MARKET_RULES_INVALID


@pytest.mark.parametrize("status", ["closed", "resolved", "unknown"])
def test_market_that_is_not_open_is_rejected(now, status):
    decision = make_engine().evaluate(make_intent(now), make_market(status=status), make_book(now), make_portfolio(), now)
    assert rejection(decision) is RiskReason.MARKET_NOT_OPEN


def test_missing_fee_schedule_is_rejected_as_unknown_fee(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(fee_schedule=None), make_book(now), make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.UNKNOWN_FEE


def test_fee_schedule_without_version_is_rejected_as_unknown_fee(now):
    decision = make_engine().evaluate(
        make_intent(now),
        make_market(fee_schedule=FeeSchedule(rate="0.025", formula="rate * price * size", metadata={})),
        make_book(now), make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.UNKNOWN_FEE


def test_disconnected_market_feed_blocks_intent(now):
    decision = make_engine().evaluate(make_intent(now), make_market(), make_book(now, connected=False), make_portfolio(), now)
    assert rejection(decision) is RiskReason.FEED_DISCONNECTED


@pytest.mark.parametrize("overrides", [{"snapshot": None}, {"synchronized": False}])
def test_unsynchronized_book_blocks_intent(now, overrides):
    decision = make_engine().evaluate(make_intent(now), make_market(), make_book(now, **overrides), make_portfolio(), now)
    assert rejection(decision) is RiskReason.FEED_UNSYNCED


def test_stale_feed_blocks_intent(now):
    stale = now - timedelta(seconds=6)
    decision = make_engine().evaluate(
        make_intent(now), make_market(),
        make_book(now, provider_timestamp=stale, received_timestamp=stale),
        make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.FEED_STALE


def test_feed_age_at_limit_allows(now):
    at_limit = now - timedelta(seconds=5)
    decision = make_engine().evaluate(
        make_intent(now), make_market(),
        make_book(now, provider_timestamp=at_limit, received_timestamp=at_limit),
        make_portfolio(), now,
    )
    assert decision.allowed is True


def test_provider_dated_book_data_older_than_limit_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(),
        make_book(now, provider_timestamp=now - timedelta(seconds=6), received_timestamp=now - timedelta(seconds=1)),
        make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.DATA_AGE_EXCEEDED


def test_book_update_without_receipt_timestamp_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now, received_timestamp=None), make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.FEED_STALE


def test_book_update_without_provider_timestamp_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now, provider_timestamp=None), make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.DATA_AGE_EXCEEDED


def requiring_reference(now):
    return make_intent(now, risk_constraints={"net_edge": Decimal("0.05"), "requires_reference": True})


def test_intent_requiring_reference_data_without_any_observed_price_is_rejected(now):
    decision = make_engine().evaluate(requiring_reference(now), make_market(), make_book(now), make_portfolio(), now)
    assert rejection(decision) is RiskReason.REFERENCE_STALE


def test_stale_reference_price_blocks_intent_that_requires_it(now):
    engine = make_engine()
    engine.observe_reference(ReferencePrice(
        symbol="BTC", provider="polybolt", source="polybolt.ws-live-v2", value_kind="spot",
        price="120000", provider_timestamp=now - timedelta(seconds=10),
        received_timestamp=now - timedelta(seconds=10),
    ))
    decision = engine.evaluate(requiring_reference(now), make_market(), make_book(now), make_portfolio(), now)
    assert rejection(decision) is RiskReason.REFERENCE_STALE


def test_fresh_reference_price_allows_intent_that_requires_it(now):
    engine = make_engine()
    engine.observe_reference(ReferencePrice(
        symbol="BTC", provider="polybolt", source="polybolt.ws-live-v2", value_kind="spot",
        price="120000", provider_timestamp=now - timedelta(seconds=1),
        received_timestamp=now - timedelta(seconds=1),
    ))
    decision = engine.evaluate(requiring_reference(now), make_market(), make_book(now), make_portfolio(), now)
    assert decision.allowed is True


def test_intent_not_requiring_reference_data_allows_without_reference_feed(now):
    decision = make_engine().evaluate(make_intent(now), make_market(), make_book(now), make_portfolio(), now)
    assert decision.allowed is True


def test_missing_bankroll_conversion_blocks_intent(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now), make_portfolio(eur_per_quote=None), now,
    )
    assert rejection(decision) is RiskReason.INVALID_BANKROLL_CONVERSION


@pytest.mark.parametrize("rate", ["0", "-1"])
def test_nonpositive_conversion_blocks_intent(now, rate):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now), make_portfolio(eur_per_quote=Decimal(rate)), now,
    )
    assert rejection(decision) is RiskReason.INVALID_BANKROLL_CONVERSION


def test_nonfinite_conversion_blocks_intent_even_when_model_validation_is_bypassed(now):
    portfolio = PortfolioSnapshot.model_construct(
        market_exposure_eur={}, total_exposure_eur=Decimal(0), daily_loss_eur=Decimal(0),
        peak_equity_eur=Decimal(50), equity_eur=Decimal(50), eur_per_quote=Decimal("NaN"),
    )
    decision = make_engine().evaluate(make_intent(now), make_market(), make_book(now), portfolio, now)
    assert rejection(decision) is RiskReason.INVALID_BANKROLL_CONVERSION


def test_latency_at_limit_allows(now):
    decision = make_engine().evaluate(
        make_intent(now, decision_at=now - timedelta(milliseconds=500)), make_market(), make_book(now),
        make_portfolio(), now,
    )
    assert decision.allowed is True


def test_latency_over_limit_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now, decision_at=now - timedelta(milliseconds=501)), make_market(), make_book(now),
        make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.EXCESSIVE_LATENCY


def test_future_dated_intent_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now, decision_at=now + timedelta(seconds=1)), make_market(), make_book(now),
        make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.EXCESSIVE_LATENCY


def test_net_edge_at_threshold_allows(now):
    decision = make_engine().evaluate(
        make_intent(now, risk_constraints={"net_edge": Decimal("0.02")}), make_market(), make_book(now),
        make_portfolio(), now,
    )
    assert decision.allowed is True


def test_net_edge_below_threshold_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now, risk_constraints={"net_edge": Decimal("0.019")}), make_market(), make_book(now),
        make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.INSUFFICIENT_EDGE


def test_missing_net_edge_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now, risk_constraints={}), make_market(), make_book(now), make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.INSUFFICIENT_EDGE


def test_non_finite_net_edge_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now, risk_constraints={"net_edge": Decimal("NaN")}), make_market(), make_book(now),
        make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.INSUFFICIENT_EDGE


def test_order_value_at_per_order_limit_allows(now):
    decision = make_engine().evaluate(
        make_intent(now, quantity="20"), make_market(), make_book(now), make_portfolio(), now,
    )
    assert decision.allowed is True


def test_order_value_over_per_order_limit_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now, quantity="20.02"), make_market(), make_book(now), make_portfolio(), now,
    )
    assert rejection(decision) is RiskReason.PER_ORDER_LIMIT_EXCEEDED


def test_market_exposure_at_limit_allows(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now),
        make_portfolio(market_exposure_eur={"market-1": Decimal(15)}, total_exposure_eur=Decimal(15)), now,
    )
    assert decision.allowed is True


def test_market_exposure_over_limit_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now),
        make_portfolio(market_exposure_eur={"market-1": Decimal("15.01")}, total_exposure_eur=Decimal("15.01")), now,
    )
    assert rejection(decision) is RiskReason.PER_MARKET_LIMIT_EXCEEDED


def test_aggregate_exposure_at_limit_allows(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now),
        make_portfolio(total_exposure_eur=Decimal(35)), now,
    )
    assert decision.allowed is True


def test_aggregate_exposure_over_limit_blocks(now):
    decision = make_engine().evaluate(
        make_intent(now), make_market(), make_book(now),
        make_portfolio(total_exposure_eur=Decimal("35.01")), now,
    )
    assert rejection(decision) is RiskReason.AGGREGATE_LIMIT_EXCEEDED


def test_spread_at_limit_allows(now):
    engine = make_engine(max_spread=0.04)
    decision = engine.evaluate(make_intent(now), make_market(), make_book(now), make_portfolio(), now)
    assert decision.allowed is True


def test_spread_over_limit_blocks(now):
    engine = make_engine(max_spread=0.04)
    wide = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.41": "100"}, asks={"0.46": "100"}))
    decision = engine.evaluate(make_intent(now), make_market(), wide, make_portfolio(), now)
    assert rejection(decision) is RiskReason.EXCESSIVE_SPREAD


def test_depth_exactly_covering_quantity_allows(now):
    book = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.41": "100"}, asks={"0.45": "10"}))
    decision = make_engine().evaluate(make_intent(now), make_market(), book, make_portfolio(), now)
    assert decision.allowed is True


def test_depth_short_of_quantity_blocks(now):
    book = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.41": "100"}, asks={"0.45": "9.99"}))
    decision = make_engine().evaluate(make_intent(now), make_market(), book, make_portfolio(), now)
    assert rejection(decision) is RiskReason.INSUFFICIENT_LIQUIDITY


def test_empty_book_blocks_as_insufficient_liquidity(now):
    book = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1))
    decision = make_engine().evaluate(make_intent(now), make_market(), book, make_portfolio(), now)
    assert rejection(decision) is RiskReason.INSUFFICIENT_LIQUIDITY


def test_slippage_at_limit_allows(now):
    engine = make_engine(max_slippage=0.005)
    book = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.41": "100"}, asks={"0.45": "5", "0.46": "5"}))
    decision = engine.evaluate(make_intent(now), make_market(), book, make_portfolio(), now)
    assert decision.allowed is True


def test_slippage_over_limit_blocks(now):
    engine = make_engine(max_slippage=0.005)
    book = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.41": "100"}, asks={"0.45": "5", "0.47": "5"}))
    decision = engine.evaluate(make_intent(now), make_market(), book, make_portfolio(), now)
    assert rejection(decision) is RiskReason.EXCESSIVE_SLIPPAGE


def test_sell_liquidity_is_measured_on_the_bid_side(now):
    engine = make_engine()
    thin_bids = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.41": "5"}, asks={"0.45": "100"}))
    sell = make_intent(now, side="sell", quantity="10", limit_price="0.40")
    assert rejection(engine.evaluate(sell, make_market(), thin_bids, make_portfolio(), now)) is RiskReason.INSUFFICIENT_LIQUIDITY

    covered_bids = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.41": "10"}, asks={"0.45": "100"}))
    assert engine.evaluate(sell, make_market(), covered_bids, make_portfolio(), now).allowed is True


def test_sell_slippage_is_measured_down_from_the_best_bid(now):
    engine = make_engine(max_slippage=0.005)
    sell = make_intent(now, side="sell", quantity="10", limit_price="0.40")
    shallow = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.42": "5", "0.41": "5"}, asks={"0.45": "100"}))
    assert engine.evaluate(sell, make_market(), shallow, make_portfolio(), now).allowed is True

    deep = make_book(now, snapshot=BookSnapshot(token_id="yes-token", sequence=1, bids={"0.43": "5", "0.41": "5"}, asks={"0.45": "100"}))
    assert rejection(engine.evaluate(sell, make_market(), deep, make_portfolio(), now)) is RiskReason.EXCESSIVE_SLIPPAGE


def test_mismatched_market_or_book_inputs_raise(now):
    engine = make_engine()
    with pytest.raises(ValueError):
        engine.evaluate(make_intent(now, market_id="market-2"), make_market(), make_book(now), make_portfolio(), now)
    with pytest.raises(ValueError):
        engine.evaluate(make_intent(now), make_market(), make_book(now, market_id="market-2"), make_portfolio(), now)
    with pytest.raises(ValueError):
        engine.evaluate(
            make_intent(now), make_market(),
            make_book(now, token_id="no-token", snapshot=BookSnapshot(token_id="no-token", sequence=1)),
            make_portfolio(), now,
        )
