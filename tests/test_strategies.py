from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from prediction_engine.config import StrategySettings, load_config
from prediction_engine.domain import (
    BookSnapshot,
    FeeSchedule,
    Market,
    MarketEvent,
    ReferencePrice,
    StrategyRun,
)
from prediction_engine.risk import BookObservation
from prediction_engine.strategies import (
    MOMENTUM_STRATEGY_VERSION,
    CompleteSetStrategy,
    MomentumConfig,
    MomentumStrategy,
    Strategy,
    StrategyContext,
    new_strategy_run,
)


@pytest.fixture
def now():
    return datetime(2026, 10, 8, 12, tzinfo=UTC)


def make_settings(**overrides):
    fields = {
        "complete_set_enabled": True, "momentum_enabled": False,
        "minimum_net_edge": 0.01, "complete_set_max_size": 5, "complete_set_size_step": 5,
        "complete_set_execution_reserve": 0, "complete_set_risk_reserve": 0,
        "complete_set_max_book_age_seconds": 5, "complete_set_intent_ttl_seconds": 30,
    }
    fields.update(overrides)
    return StrategySettings(**fields)


def make_market(**overrides):
    fields = {
        "market_id": "market-1", "token_ids": ["yes-token", "no-token"], "outcomes": ["Yes", "No"],
        "title": "BTC up or down", "rules": "Resolves Yes when the close is above the open",
        "resolution_source": "Chainlink BTC/USD", "tick_size": "0.01", "minimum_size": "1",
        "fee_schedule": FeeSchedule(
            rate="0", formula="shares * rate * p * (1-p)", metadata={"version": "provider:0"},
        ),
        "status": "open", "asset": "BTC",
    }
    fields.update(overrides)
    return Market(**fields)


def make_observation(now, token_id, asks, **overrides):
    fields = {
        "market_id": "market-1", "token_id": token_id,
        "snapshot": BookSnapshot(token_id=token_id, sequence=1, bids={}, asks=asks),
        "provider_timestamp": now - timedelta(seconds=1),
        "received_timestamp": now - timedelta(seconds=1),
        "connected": True, "synchronized": True,
    }
    fields.update(overrides)
    return BookObservation(**fields)


def make_books(now, **overrides):
    books = {
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}),
        "no-token": make_observation(now, "no-token", {"0.40": "100"}),
    }
    books.update(overrides)
    return books


def make_context(now, **overrides):
    market = overrides.pop("market", make_market())
    books = overrides.pop("books", make_books(now))
    fields = {"run_id": "run-1", "now": now, "market": market, "books": books}
    fields.update(overrides)
    return StrategyContext(**fields)


def make_event(now, **overrides):
    fields = {
        "event_type": "book_snapshot", "raw_payload": {"asset_id": "yes-token"},
        "provider_timestamp": now, "received_timestamp": now,
        "source": "test", "schema_version": "test-v1", "event_id": "event-1",
    }
    fields.update(overrides)
    return MarketEvent(**fields)


def make_strategy(**setting_overrides):
    return CompleteSetStrategy(settings=make_settings(**setting_overrides))


def detect(strategy, context, event=None):
    event = event or make_event(context.now)
    strategy.pop_opportunities()
    intents = strategy.on_event(event, context)
    opportunities = strategy.pop_opportunities()
    return opportunities, intents


# --- no edge ---


def test_no_opportunity_when_both_ask_ladders_sum_to_at_least_the_payout(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.50": "100"}),
        "no-token": make_observation(now, "no-token", {"0.50": "100"}),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


def test_no_opportunity_when_gross_edge_is_negative(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.51": "100"}),
        "no-token": make_observation(now, "no-token", {"0.50": "100"}),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


# --- positive gross but negative net edge ---


def test_positive_gross_edge_but_negative_net_edge_emits_nothing(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}),
        "no-token": make_observation(now, "no-token", {"0.40": "100"}),
    }))
    strategy = make_strategy(complete_set_execution_reserve=0.1, complete_set_risk_reserve=0.15)
    opportunities, intents = detect(strategy, context)
    assert opportunities == []
    assert intents == []


# --- component preservation and market-specific fees ---


def test_opportunity_preserves_every_cost_component(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}),
        "no-token": make_observation(now, "no-token", {"0.41": "100"}),
    }))
    strategy = make_strategy(
        complete_set_execution_reserve=0.01, complete_set_risk_reserve=0.02,
    )
    market = make_market(fee_schedule=FeeSchedule(
        rate="0.02", formula="shares * rate * p * (1-p)", metadata={"version": "provider:200"},
    ))
    opportunities, intents = detect(strategy, make_context(now, market=market, books=context.books))
    (opportunity,) = opportunities
    assert opportunity.size == Decimal(5)
    assert opportunity.gross_edge == Decimal("0.95")
    assert opportunity.net_edge == Decimal("0.75181")
    assert opportunity.costs == {
        "cost_yes": Decimal("2.00"), "cost_no": Decimal("2.05"), "gross_cost": Decimal("4.05"),
        "fees_yes": Decimal("0.024"), "fees_no": Decimal("0.02419"), "fees": Decimal("0.04819"),
        "execution_reserve": Decimal("0.05"), "risk_reserve": Decimal("0.10"),
    }
    assert len(intents) == 2


def test_fee_rates_are_market_specific(now):
    books = make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}),
        "no-token": make_observation(now, "no-token", {"0.41": "100"}),
    })
    cheap = make_market(fee_schedule=FeeSchedule(
        rate="0.02", formula="shares * rate * p * (1-p)", metadata={"version": "provider:200"},
    ))
    expensive = make_market(fee_schedule=FeeSchedule(
        rate="0.20", formula="shares * rate * p * (1-p)", metadata={"version": "provider:2000"},
    ))
    (cheap_opp,) = detect(make_strategy(), make_context(now, market=cheap, books=books))[0]
    (rich_opp,) = detect(make_strategy(), make_context(now, market=expensive, books=books))[0]
    assert cheap_opp.costs["fees"] == Decimal("0.04819")
    assert rich_opp.costs["fees"] == Decimal("0.4819")
    assert cheap_opp.net_edge == Decimal("0.90181")
    assert rich_opp.net_edge == Decimal("0.4681")


def test_unknown_fee_blocks_the_opportunity(now):
    market = make_market(fee_schedule=None)
    context = make_context(now, market=market)
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


# --- unequal depths ---


def test_unequal_depths_limit_size_to_the_thinner_ladder(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "3"}),
        "no-token": make_observation(now, "no-token", {"0.40": "100"}),
    }))
    strategy = make_strategy(complete_set_max_size=10, complete_set_size_step=5)
    (opportunity,) = detect(strategy, context)[0]
    assert opportunity.size == Decimal(3)
    assert opportunity.gross_edge == Decimal("0.6")
    _, intents = detect(strategy, context)
    assert [intent.quantity for intent in intents] == [Decimal(3), Decimal(3)]


def test_depth_below_market_minimum_size_emits_nothing(now):
    market = make_market(minimum_size="6")
    context = make_context(now, market=market, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "4"}),
        "no-token": make_observation(now, "no-token", {"0.40": "100"}),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


def test_walk_consumes_multiple_ask_levels_and_limits_each_leg(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "2", "0.42": "10"}),
        "no-token": make_observation(now, "no-token", {"0.40": "10"}),
    }))
    strategy = make_strategy()
    opportunities, intents = detect(strategy, context)
    (opportunity,) = opportunities
    assert opportunity.size == Decimal(5)
    assert opportunity.costs["cost_yes"] == Decimal("2.06")
    assert opportunity.costs["cost_no"] == Decimal("2.00")
    assert opportunity.gross_edge == Decimal("0.94")
    assert intents[0].limit_price == Decimal("0.42")
    assert intents[1].limit_price == Decimal("0.40")


# --- stale / unsynchronized books ---


def test_stale_book_blocks_the_opportunity(now):
    stale = now - timedelta(seconds=10)
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}, provider_timestamp=stale, received_timestamp=stale),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


def test_future_dated_book_blocks_the_opportunity(now):
    future = now + timedelta(seconds=2)
    context = make_context(now, books=make_books(now, **{
        "no-token": make_observation(now, "no-token", {"0.40": "100"}, provider_timestamp=future, received_timestamp=future),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


def test_unsynchronized_book_blocks_the_opportunity(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}, synchronized=False),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


def test_disconnected_feed_blocks_the_opportunity(now):
    context = make_context(now, books=make_books(now, **{
        "no-token": make_observation(now, "no-token", {"0.40": "100"}, connected=False),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


def test_missing_snapshot_or_empty_asks_blocks_the_opportunity(now):
    without_snapshot = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}, snapshot=None),
    }))
    assert detect(make_strategy(), without_snapshot)[0] == []
    empty_asks = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {}),
    }))
    assert detect(make_strategy(), empty_asks)[0] == []


# --- invalid market ---


def test_closed_market_blocks_the_opportunity(now):
    context = make_context(now, market=make_market(status="closed"))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


def test_blank_rules_block_the_opportunity(now):
    context = make_context(now, market=make_market(rules="   "))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


# --- minimum-edge boundary ---


def test_net_edge_exactly_at_the_configured_minimum_is_emitted(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}),
        "no-token": make_observation(now, "no-token", {"0.40": "100"}),
    }))
    strategy = make_strategy(minimum_net_edge=1.0)
    opportunities, intents = detect(strategy, context)
    assert len(opportunities) == 1
    assert opportunities[0].net_edge == Decimal(1)
    assert len(intents) == 2


def test_net_edge_just_below_the_configured_minimum_emits_nothing(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}),
        "no-token": make_observation(now, "no-token", {"0.40": "100"}),
    }))
    strategy = make_strategy(minimum_net_edge=1.0000001)
    opportunities, intents = detect(strategy, context)
    assert opportunities == []
    assert intents == []


def test_zero_net_edge_never_emits_even_with_a_zero_minimum(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.50": "100"}),
        "no-token": make_observation(now, "no-token", {"0.50": "100"}),
    }))
    strategy = make_strategy(minimum_net_edge=0)
    opportunities, intents = detect(strategy, context)
    assert opportunities == []
    assert intents == []


# --- paired intents ---


def test_emits_paired_bounded_intents_tied_to_the_opportunity(now):
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}),
        "no-token": make_observation(now, "no-token", {"0.40": "100"}),
    }))
    strategy = make_strategy()
    opportunities, intents = detect(strategy, context)
    (opportunity,) = opportunities
    assert len(intents) == 2
    yes_intent, no_intent = intents
    assert yes_intent.token_id == "yes-token" and yes_intent.outcome == "Yes"
    assert no_intent.token_id == "no-token" and no_intent.outcome == "No"
    for intent in intents:
        assert intent.side == "buy"
        assert intent.quantity == opportunity.size
        assert intent.market_id == "market-1"
        assert intent.limit_price == Decimal("0.40")
        assert intent.decision_at == now
        assert intent.expires_at == now + timedelta(seconds=30)
        assert intent.risk_constraints["opportunity_id"] == opportunity.opportunity_id
        assert intent.risk_constraints["pair_id"] == opportunity.opportunity_id
        assert intent.risk_constraints["net_edge"] == opportunity.net_edge
        assert intent.risk_constraints["strategy"] == "complete_set"
        assert intent.risk_constraints["strategy_version"] == CompleteSetStrategy.version
    assert yes_intent.intent_id != no_intent.intent_id
    assert opportunity.causal_event_id == "event-1"
    assert opportunity.strategy == "complete_set"
    assert opportunity.observed_at == now


def test_never_emits_a_single_leg_when_one_ladder_is_empty(now):
    context = make_context(now, books=make_books(now, **{
        "no-token": make_observation(now, "no-token", {}),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert opportunities == []
    assert intents == []


def test_opportunity_outbox_is_drained_once(now):
    context = make_context(now)
    strategy = make_strategy()
    assert strategy.on_event(make_event(now), context) != []
    assert len(strategy.pop_opportunities()) == 1
    assert strategy.pop_opportunities() == []


def test_causal_event_id_falls_back_deterministically_without_provider_id(now):
    context = make_context(now)
    event = make_event(now, event_id=None)
    (opportunity,) = detect(make_strategy(), context, event)[0]
    assert opportunity.causal_event_id == "test:book_snapshot:2026-10-08T12:00:00+00:00"


def test_causal_event_id_fallback_includes_the_local_arrival_counter(now):
    context = make_context(now)
    event = make_event(now, event_id=None, raw_payload={"asset_id": "yes-token", "local_arrival_counter": 41})
    (opportunity,) = detect(make_strategy(), context, event)[0]
    assert opportunity.causal_event_id == "test:book_snapshot:2026-10-08T12:00:00+00:00:41"


# --- size candidates ---


def test_size_candidates_are_capped_by_configured_max_size(now):
    strategy = make_strategy(complete_set_max_size=7, complete_set_size_step=3)
    (opportunity,) = detect(strategy, make_context(now))[0]
    assert opportunity.size == Decimal(6)


def test_candidates_below_market_minimum_size_are_skipped(now):
    market = make_market(minimum_size="6")
    context = make_context(now, market=market)
    (opportunity,) = detect(make_strategy(complete_set_max_size=10, complete_set_size_step=5), context)[0]
    assert opportunity.size == Decimal(10)


# --- protocol, run identity, determinism ---


def test_complete_set_strategy_satisfies_the_strategy_protocol():
    strategy = make_strategy()
    assert isinstance(strategy, Strategy)
    assert strategy.name == "complete_set"
    assert strategy.version == "1.0.0"


def test_config_identity_is_deterministic_and_config_sensitive():
    first = make_strategy()
    second = make_strategy()
    assert first.config_identity == second.config_identity
    assert len(first.config_identity) == 64
    assert first.config_identity != make_strategy(minimum_net_edge=0.02).config_identity


def test_every_strategy_run_carries_version_and_config_identity(now):
    strategy = make_strategy()
    run = new_strategy_run(strategy, run_id="run-1", started_at=now, bankroll=Decimal(50))
    assert isinstance(run, StrategyRun)
    assert run.strategy == "complete_set"
    assert run.strategy_version == "1.0.0"
    assert run.metrics["config_identity"] == strategy.config_identity
    assert run.status == "running"
    assert run.ended_at is None


def test_same_inputs_produce_identical_opportunities_and_intents(now):
    context = make_context(now)
    first_opportunities, first_intents = detect(make_strategy(), context)
    second_opportunities, second_intents = detect(make_strategy(), context)
    assert first_opportunities == second_opportunities
    assert first_intents == second_intents
    assert first_opportunities[0].opportunity_id == second_opportunities[0].opportunity_id


def test_disabled_strategy_emits_nothing(now):
    context = make_context(now)
    opportunities, intents = detect(make_strategy(complete_set_enabled=False), context)
    assert opportunities == []
    assert intents == []


def test_non_book_events_are_ignored(now):
    context = make_context(now)
    event = make_event(now, event_type="last_trade")
    opportunities, intents = detect(make_strategy(), context, event)
    assert opportunities == []
    assert intents == []


# --- context and config validation ---


def test_context_requires_books_for_exactly_the_market_tokens(now):
    with pytest.raises(ValidationError):
        make_context(now, books={"yes-token": make_observation(now, "yes-token", {"0.40": "100"})})
    with pytest.raises(ValidationError):
        make_context(now, books=make_books(now, **{"extra-token": make_observation(now, "extra-token", {"0.10": "5"})}))


def test_context_rejects_mismatched_book_metadata(now):
    with pytest.raises(ValidationError):
        make_context(now, books={"yes-token": make_observation(now, "no-token", {"0.40": "100"}),
                                 "no-token": make_observation(now, "no-token", {"0.40": "100"})})
    with pytest.raises(ValidationError):
        make_context(now, books={
            "yes-token": make_observation(now, "yes-token", {"0.40": "100"}),
            "no-token": make_observation(now, "no-token", {"0.40": "100"}, market_id="market-2"),
        })


def test_settings_reject_a_step_larger_than_the_maximum_size():
    with pytest.raises(ValidationError):
        make_settings(complete_set_max_size=5, complete_set_size_step=10)


def test_example_config_loads_the_new_strategy_keys():
    path = Path(__file__).parents[1] / "config" / "example.toml"
    config = load_config(path)
    assert config.strategy.complete_set_max_size == 5
    assert config.strategy.complete_set_size_step == 1
    assert config.strategy.complete_set_execution_reserve == 0.005
    assert config.strategy.complete_set_risk_reserve == 0.01
    assert config.strategy.complete_set_max_book_age_seconds == 5
    assert config.strategy.complete_set_intent_ttl_seconds == 30


# --- outcome-keyed leg labels ---


def test_cost_components_follow_outcome_names_not_token_order(now):
    market = make_market(token_ids=["up-token", "down-token"], outcomes=["Up", "Down"])
    books = {
        "up-token": make_observation(now, "up-token", {"0.40": "100"}),
        "down-token": make_observation(now, "down-token", {"0.41": "100"}),
    }
    (opportunity,) = detect(make_strategy(), make_context(now, market=market, books=books))[0]
    assert opportunity.costs["cost_up"] == Decimal("2.00")
    assert opportunity.costs["cost_down"] == Decimal("2.05")
    assert "cost_yes" not in opportunity.costs
    assert "cost_no" not in opportunity.costs
    assert opportunity.costs["fees_up"] == Decimal(0)
    assert opportunity.costs["fees_down"] == Decimal(0)


# --- boundary cells and zero fees ---


def test_book_age_exactly_at_the_configured_limit_still_emits(now):
    boundary = now - timedelta(seconds=5)
    context = make_context(now, books=make_books(now, **{
        "yes-token": make_observation(now, "yes-token", {"0.40": "100"}, provider_timestamp=boundary, received_timestamp=boundary),
    }))
    opportunities, intents = detect(make_strategy(), context)
    assert len(opportunities) == 1
    assert len(intents) == 2


def test_zero_rate_fee_schedule_records_zero_fees(now):
    (opportunity,) = detect(make_strategy(), make_context(now))[0]
    assert opportunity.costs["fees"] == Decimal(0)
    assert opportunity.costs["fees_yes"] == Decimal(0)
    assert opportunity.costs["fees_no"] == Decimal(0)


# --- momentum benchmark strategy (experimental; never called arbitrage) ---


def make_updown_market(**overrides):
    fields = {
        "market_id": "updown-market-1", "token_ids": ["up-token", "down-token"], "outcomes": ["Up", "Down"],
        "title": "BTC up or down", "rules": "Resolves Up when the close is above the open",
        "resolution_source": "Chainlink BTC/USD", "tick_size": "0.01", "minimum_size": "1",
        "fee_schedule": FeeSchedule(
            rate="0", formula="shares * rate * p * (1-p)", metadata={"version": "provider:0"},
        ),
        "status": "open", "asset": "BTC",
    }
    fields.update(overrides)
    return Market(**fields)


def make_updown_books(now, *, up_ask="0.40", down_ask="0.60", **overrides):
    books = {
        "up-token": make_observation(now, "up-token", {up_ask: "100"}, market_id="updown-market-1"),
        "down-token": make_observation(now, "down-token", {down_ask: "100"}, market_id="updown-market-1"),
    }
    books.update(overrides)
    return books


def make_reference(price, timestamp, *, symbol="BTC", value_kind="spot", is_snapshot=False):
    return ReferencePrice(
        symbol=symbol, provider="test-provider", source="test", value_kind=value_kind,
        price=price, provider_timestamp=timestamp, received_timestamp=timestamp,
        is_snapshot=is_snapshot,
    )


def momentum_history(now, *, start_price="100", end_price="100.25", window_seconds=60, end_age_seconds=1):
    return [
        make_reference(start_price, now - timedelta(seconds=window_seconds)),
        make_reference(end_price, now - timedelta(seconds=end_age_seconds)),
    ]


def make_momentum_settings(**overrides):
    fields = {
        "complete_set_enabled": False, "momentum_enabled": True,
        "momentum_window_seconds": 60, "momentum_threshold_bps": 25,
        "momentum_delay_ms": 0, "momentum_max_price_age_ms": 5000,
        "momentum_max_entry_price": 0.99, "momentum_intent_ttl_seconds": 30,
    }
    fields.update(overrides)
    return StrategySettings(**fields)


def momentum_strategy(**setting_overrides):
    return MomentumStrategy(settings=make_momentum_settings(**setting_overrides))


def momentum_context(now, **overrides):
    overrides.setdefault("market", make_updown_market())
    overrides.setdefault("books", make_updown_books(now))
    overrides.setdefault("reference", momentum_history(now))
    return make_context(now, **overrides)


def test_momentum_config_matches_the_plan_interface_and_rejects_invalid_values():
    config = MomentumConfig(window_seconds=60, threshold_bps=25)
    assert config.delay_ms == 0
    assert config.max_price_age_ms == 5000
    assert config.max_entry_price == 0.99
    with pytest.raises(ValidationError):
        MomentumConfig(threshold_bps=25)
    with pytest.raises(ValidationError):
        MomentumConfig(window_seconds=0, threshold_bps=25)
    with pytest.raises(ValidationError):
        MomentumConfig(window_seconds=60, threshold_bps=25, unexpected=1)


def test_momentum_strategy_satisfies_the_strategy_protocol():
    strategy = momentum_strategy()
    assert isinstance(strategy, Strategy)
    assert strategy.name == "momentum"
    assert strategy.version == MOMENTUM_STRATEGY_VERSION


def test_momentum_config_identity_is_deterministic_and_threshold_sensitive():
    first = momentum_strategy()
    second = momentum_strategy()
    assert first.config_identity == second.config_identity
    assert len(first.config_identity) == 64
    assert first.config_identity != momentum_strategy(momentum_threshold_bps=26).config_identity


def test_context_accepts_optional_reference_history(now):
    assert make_context(now).reference is None
    history = momentum_history(now)
    assert make_context(now, reference=history).reference == history


def test_up_move_exactly_at_the_threshold_emits_a_buy_up_intent(now):
    opportunities, intents = detect(momentum_strategy(), momentum_context(now))
    (opportunity,) = opportunities
    (intent,) = intents
    assert intent.token_id == "up-token"
    assert intent.outcome == "Up"
    assert intent.side == "buy"
    assert intent.market_id == "updown-market-1"
    assert intent.quantity == Decimal(1)
    assert intent.limit_price == Decimal("0.40")
    assert intent.decision_at == now
    assert intent.expires_at == now + timedelta(seconds=30)
    assert intent.intent_id == f"{opportunity.opportunity_id}:up-token"
    assert opportunity.size == Decimal(1)
    assert opportunity.gross_edge == Decimal(0)
    assert opportunity.net_edge == Decimal(0)
    assert opportunity.observed_at == now
    assert opportunity.causal_event_id == "event-1"
    assert opportunity.strategy == "momentum"


def test_up_move_just_below_the_threshold_emits_nothing(now):
    context = momentum_context(now, reference=momentum_history(now, end_price="100.2499"))
    assert detect(momentum_strategy(), context) == ([], [])


def test_down_move_exactly_at_the_threshold_emits_a_buy_down_intent(now):
    context = momentum_context(now, reference=momentum_history(now, end_price="99.75"))
    (opportunity,) = detect(momentum_strategy(), context)[0]
    (intent,) = detect(momentum_strategy(), context)[1]
    assert intent.token_id == "down-token"
    assert intent.outcome == "Down"
    assert intent.limit_price == Decimal("0.60")
    assert opportunity.signal["direction"] == "down"


def test_down_move_just_below_the_threshold_emits_nothing(now):
    context = momentum_context(now, reference=momentum_history(now, end_price="99.7501"))
    assert detect(momentum_strategy(), context) == ([], [])


def test_insufficient_history_without_a_window_start_price_emits_nothing(now):
    history = [make_reference("100.25", now - timedelta(seconds=1))]
    assert detect(momentum_strategy(), momentum_context(now, reference=history)) == ([], [])


def test_missing_reference_feed_emits_nothing_without_raising(now):
    strategy = momentum_strategy()
    assert detect(strategy, momentum_context(now, reference=None)) == ([], [])
    assert detect(strategy, momentum_context(now, reference=[])) == ([], [])


def test_reference_history_for_another_symbol_emits_nothing(now):
    history = [
        make_reference("100", now - timedelta(seconds=60), symbol="ETH"),
        make_reference("100.25", now - timedelta(seconds=1), symbol="ETH"),
    ]
    assert detect(momentum_strategy(), momentum_context(now, reference=history)) == ([], [])


def test_twap_only_history_emits_nothing(now):
    history = [
        make_reference("100", now - timedelta(seconds=60), value_kind="twap"),
        make_reference("100.25", now - timedelta(seconds=1), value_kind="twap"),
    ]
    assert detect(momentum_strategy(), momentum_context(now, reference=history)) == ([], [])


def test_stale_reference_price_emits_nothing(now):
    history = [
        make_reference("100", now - timedelta(seconds=60)),
        make_reference("100.25", now - timedelta(seconds=6)),
    ]
    assert detect(momentum_strategy(), momentum_context(now, reference=history)) == ([], [])


def test_reference_age_exactly_at_the_limit_is_accepted(now):
    history = momentum_history(now, end_age_seconds=5)
    opportunities, intents = detect(momentum_strategy(), momentum_context(now, reference=history))
    assert len(opportunities) == 1
    assert len(intents) == 1


def test_future_dated_reference_price_is_ignored(now):
    history = [
        make_reference("100", now - timedelta(seconds=60)),
        make_reference("100.1", now - timedelta(seconds=2)),
        make_reference("100.5", now + timedelta(seconds=5)),
    ]
    assert detect(momentum_strategy(), momentum_context(now, reference=history)) == ([], [])


def test_stale_book_blocks_the_entry(now):
    stale = now - timedelta(seconds=10)
    books = make_updown_books(now, **{
        "up-token": make_observation(
            now, "up-token", {"0.40": "100"}, market_id="updown-market-1",
            provider_timestamp=stale, received_timestamp=stale,
        ),
    })
    assert detect(momentum_strategy(), momentum_context(now, books=books)) == ([], [])


def test_unhealthy_book_blocks_the_entry(now):
    disconnected = make_updown_books(now, **{
        "up-token": make_observation(now, "up-token", {"0.40": "100"}, market_id="updown-market-1", connected=False),
    })
    assert detect(momentum_strategy(), momentum_context(now, books=disconnected)) == ([], [])
    unsynchronized = make_updown_books(now, **{
        "down-token": make_observation(now, "down-token", {"0.60": "100"}, market_id="updown-market-1", synchronized=False),
    })
    assert detect(momentum_strategy(), momentum_context(now, books=unsynchronized)) == ([], [])
    future = now + timedelta(seconds=2)
    future_book = make_updown_books(now, **{
        "up-token": make_observation(
            now, "up-token", {"0.40": "100"}, market_id="updown-market-1",
            provider_timestamp=future, received_timestamp=future,
        ),
    })
    assert detect(momentum_strategy(), momentum_context(now, books=future_book)) == ([], [])


def test_delayed_entry_waits_for_the_configured_delay(now):
    strategy = momentum_strategy(momentum_delay_ms=1000)
    assert detect(strategy, momentum_context(now)) == ([], [])
    assert detect(strategy, momentum_context(now + timedelta(milliseconds=500))) == ([], [])
    opportunities, intents = detect(strategy, momentum_context(now + timedelta(seconds=1)))
    (opportunity,) = opportunities
    assert len(intents) == 1
    assert opportunity.signal["crossing_timestamp"] == now.isoformat()


def test_delayed_entry_checks_the_price_cap_at_entry_time(now):
    strategy = momentum_strategy(momentum_delay_ms=1000, momentum_max_entry_price=0.5)
    assert detect(strategy, momentum_context(now)) == ([], [])
    capped = momentum_context(
        now + timedelta(seconds=1), books=make_updown_books(now + timedelta(seconds=1), up_ask="0.99"),
    )
    assert detect(strategy, capped) == ([], [])
    opportunities, intents = detect(strategy, momentum_context(now + timedelta(seconds=2)))
    assert len(opportunities) == 1
    assert len(intents) == 1
    assert intents[0].limit_price == Decimal("0.40")


def test_entry_price_exactly_at_the_cap_is_accepted(now):
    context = momentum_context(now, books=make_updown_books(now, up_ask="0.50"))
    opportunities, intents = detect(momentum_strategy(momentum_max_entry_price=0.5), context)
    assert len(opportunities) == 1
    assert len(intents) == 1
    assert intents[0].limit_price == Decimal("0.50")


def test_entry_price_above_the_cap_emits_nothing(now):
    context = momentum_context(now, books=make_updown_books(now, up_ask="0.51"))
    assert detect(momentum_strategy(momentum_max_entry_price=0.5), context) == ([], [])


def test_pending_crossing_is_cancelled_while_the_signal_reverts(now):
    strategy = momentum_strategy(momentum_delay_ms=1000)
    assert detect(strategy, momentum_context(now)) == ([], [])
    reverted = momentum_context(
        now + timedelta(seconds=2),
        reference=momentum_history(now + timedelta(seconds=2), end_price="100.1"),
    )
    assert detect(strategy, reverted) == ([], [])
    rearmed_at = now + timedelta(seconds=2, milliseconds=100)
    assert detect(strategy, momentum_context(rearmed_at)) == ([], [])
    opportunities, intents = detect(strategy, momentum_context(now + timedelta(seconds=3, milliseconds=100)))
    (opportunity,) = opportunities
    assert len(intents) == 1
    assert opportunity.signal["crossing_timestamp"] == rearmed_at.isoformat()


def test_emits_at_most_one_intent_per_crossing(now):
    strategy = momentum_strategy()
    assert len(detect(strategy, momentum_context(now))[1]) == 1
    assert detect(strategy, momentum_context(now + timedelta(seconds=1))) == ([], [])


def test_closed_market_emits_nothing(now):
    context = momentum_context(now, market=make_updown_market(status="closed"))
    assert detect(momentum_strategy(), context) == ([], [])


def test_market_without_an_up_down_outcome_pair_emits_nothing(now):
    context = momentum_context(now, market=make_market(), books=make_books(now))
    assert detect(momentum_strategy(), context) == ([], [])


def test_market_without_an_asset_emits_nothing(now):
    context = momentum_context(now, market=make_updown_market(asset=None))
    assert detect(momentum_strategy(), context) == ([], [])


def test_opportunity_carries_signal_inputs_and_strategy_version(now):
    (opportunity,) = detect(momentum_strategy(), momentum_context(now))[0]
    assert opportunity.strategy_version == MOMENTUM_STRATEGY_VERSION
    assert opportunity.signal["reference_kind"] == "spot"
    assert opportunity.signal["window_seconds"] == "60"
    assert opportunity.signal["window_start_price"] == "100"
    assert opportunity.signal["window_end_price"] == "100.25"
    assert Decimal(opportunity.signal["change_bps"]) == Decimal(25)
    assert Decimal(opportunity.signal["threshold_bps"]) == Decimal(25)
    assert opportunity.signal["direction"] == "up"
    assert opportunity.signal["crossing_timestamp"] == now.isoformat()


def test_intent_risk_constraints_require_reference_and_carry_zero_net_edge(now):
    strategy = momentum_strategy()
    opportunities, intents = detect(strategy, momentum_context(now))
    (opportunity,) = opportunities
    constraints = intents[0].risk_constraints
    assert constraints["requires_reference"] is True
    assert constraints["net_edge"] == Decimal(0)
    assert constraints["strategy"] == "momentum"
    assert constraints["strategy_version"] == MOMENTUM_STRATEGY_VERSION
    assert constraints["config_identity"] == strategy.config_identity
    assert constraints["opportunity_id"] == opportunity.opportunity_id


def test_same_inputs_produce_identical_momentum_opportunities_and_intents(now):
    context = momentum_context(now)
    first_opportunities, first_intents = detect(momentum_strategy(), context)
    second_opportunities, second_intents = detect(momentum_strategy(), context)
    assert first_opportunities == second_opportunities
    assert first_intents == second_intents
    assert first_opportunities[0].opportunity_id == second_opportunities[0].opportunity_id


def test_momentum_disabled_emits_nothing(now):
    context = momentum_context(now)
    assert detect(momentum_strategy(momentum_enabled=False), context) == ([], [])


def test_momentum_ignores_non_book_events(now):
    event = make_event(now, event_type="last_trade")
    assert detect(momentum_strategy(), momentum_context(now), event) == ([], [])


def test_momentum_opportunity_outbox_is_drained_once(now):
    strategy = momentum_strategy()
    assert strategy.on_event(make_event(now), momentum_context(now)) != []
    assert len(strategy.pop_opportunities()) == 1
    assert strategy.pop_opportunities() == []


def test_example_config_loads_the_momentum_entry_keys():
    path = Path(__file__).parents[1] / "config" / "example.toml"
    strategy = load_config(path).strategy
    assert strategy.momentum_window_seconds == 60
    assert strategy.momentum_threshold_bps == 25
    assert strategy.momentum_delay_ms == 0
    assert strategy.momentum_max_price_age_ms == 5000
    assert strategy.momentum_max_entry_price == 0.99
    assert strategy.momentum_intent_ttl_seconds == 30


def test_zero_baseline_price_blocks_the_signal_without_raising(now):
    zero_start = ReferencePrice.model_construct(
        symbol="BTC", provider="test-provider", source="test", value_kind="spot",
        price=Decimal(0), provider_timestamp=now - timedelta(seconds=60),
        received_timestamp=now - timedelta(seconds=60),
    )
    history = [zero_start, make_reference("100.25", now - timedelta(seconds=1))]
    assert detect(momentum_strategy(), momentum_context(now, reference=history)) == ([], [])


def test_snapshot_price_can_anchor_the_window_start(now):
    history = [
        make_reference("100", now - timedelta(seconds=60), is_snapshot=True),
        make_reference("100.25", now - timedelta(seconds=1)),
    ]
    opportunities, intents = detect(momentum_strategy(), momentum_context(now, reference=history))
    assert len(opportunities) == 1
    assert len(intents) == 1


def test_closing_market_via_a_non_book_event_prunes_the_crossing(now):
    strategy = momentum_strategy(momentum_delay_ms=1000)
    assert detect(strategy, momentum_context(now)) == ([], [])
    closed_market = make_updown_market(status="closed")
    assert strategy.on_event(make_event(now, event_type="market_resolved"), momentum_context(now, market=closed_market)) == []
    assert detect(strategy, momentum_context(now, market=closed_market)) == ([], [])
    rearmed_at = now + timedelta(seconds=2)
    assert detect(strategy, momentum_context(rearmed_at)) == ([], [])
    opportunities, intents = detect(strategy, momentum_context(now + timedelta(seconds=3)))
    (opportunity,) = opportunities
    assert len(intents) == 1
    assert opportunity.signal["crossing_timestamp"] == rearmed_at.isoformat()


def test_momentum_config_forbids_a_zero_threshold():
    with pytest.raises(ValidationError):
        MomentumConfig(window_seconds=60, threshold_bps=0)


def test_crossing_state_cache_is_bounded_and_evicts_the_oldest(now):
    strategy = momentum_strategy()
    for index in range(1029):
        market = make_updown_market(market_id=f"updown-market-{index}")
        context = make_context(
            now,
            market=market,
            books={
                "up-token": make_observation(now, "up-token", {"0.40": "100"}, market_id=f"updown-market-{index}"),
                "down-token": make_observation(now, "down-token", {"0.60": "100"}, market_id=f"updown-market-{index}"),
            },
            reference=momentum_history(now),
        )
        assert len(detect(strategy, context)[1]) == 1
    assert len(strategy._crossings) <= 1024
    assert "updown-market-0" not in strategy._crossings
    assert "updown-market-4" not in strategy._crossings
    assert "updown-market-5" in strategy._crossings
    assert "updown-market-1028" in strategy._crossings
