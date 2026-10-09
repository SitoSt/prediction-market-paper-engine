from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from prediction_engine.domain import BookSnapshot, FeeSchedule, OrderIntent
from prediction_engine.execution import (
    ExecutionReason,
    ExecutionResult,
    ExecutionStatus,
    PaperExecutor,
)
from prediction_engine.risk import BookObservation
from prediction_engine.venues.polymarket import UnknownFee


@pytest.fixture
def now():
    return datetime(2026, 10, 8, 12, tzinfo=UTC)


SCHEDULE_FORMULA = "shares * rate * p * (1-p)"


def make_schedule(rate: str = "0.02", version: str = "provider:200") -> FeeSchedule:
    return FeeSchedule(rate=rate, formula=SCHEDULE_FORMULA, metadata={"version": version})


def make_intent(now, **overrides) -> OrderIntent:
    fields = {
        "intent_id": "intent-1", "market_id": "market-1", "token_id": "yes-token", "outcome": "Yes",
        "side": "buy", "quantity": "4", "limit_price": "0.50", "decision_at": now,
        "expires_at": now + timedelta(seconds=30), "risk_constraints": {},
    }
    fields.update(overrides)
    return OrderIntent(**fields)


def make_book(now, asks=None, bids=None, **overrides) -> BookObservation:
    token_id = overrides.get("token_id", "yes-token")
    fields = {
        "market_id": "market-1", "token_id": token_id,
        "snapshot": BookSnapshot(
            token_id=token_id, sequence=1,
            bids=bids if bids is not None else {},
            asks=asks if asks is not None else {"0.40": "10"},
        ),
        "provider_timestamp": now, "received_timestamp": now,
        "connected": True, "synchronized": True,
    }
    fields.update(overrides)
    return BookObservation(**fields)


def make_executor(latency_ms: int = 1000, max_book_age_seconds: float = 5) -> PaperExecutor:
    return PaperExecutor(latency_ms=latency_ms, max_book_age_seconds=max_book_age_seconds)


def rejection(result: ExecutionResult) -> ExecutionReason:
    assert result.status is ExecutionStatus.REJECTED
    assert result.fills == []
    assert result.reason is not None
    return result.reason


def paired_intents(now, **leg_overrides) -> tuple[OrderIntent, OrderIntent]:
    constraints = {"pair_id": "pair-1", "opportunity_id": "opp-1"}
    leg_yes = make_intent(
        now, intent_id="opp-1:yes-token", risk_constraints=dict(constraints), **leg_overrides,
    )
    leg_no = make_intent(
        now, intent_id="opp-1:no-token", token_id="no-token", outcome="No",
        risk_constraints=dict(constraints), **leg_overrides,
    )
    return leg_yes, leg_no


# --- fills: full / partial / none -------------------------------------------------


def test_full_fill_reports_totals_fees_and_execution_timestamp(now):
    result = make_executor().execute(make_intent(now), now, make_book(now, asks={"0.40": "10"}), make_schedule())

    assert result.status is ExecutionStatus.FILLED
    assert result.reason is None
    assert result.requested_quantity == Decimal(4)
    assert result.filled_quantity == Decimal(4)
    assert result.unfilled_quantity == Decimal(0)
    # 4 shares * 0.02 * 0.40 * (1 - 0.40) = 0.0192
    assert result.average_price == Decimal("0.40")
    assert result.total_fee == Decimal("0.0192")
    assert result.best_price == Decimal("0.40")
    assert result.worst_price == Decimal("0.40")
    assert result.depth_slippage == Decimal(0)
    assert result.decision_at == now
    assert result.executed_at == now + timedelta(milliseconds=1000)
    assert result.latency_ms == Decimal(1000)
    assert len(result.fills) == 1
    fill = result.fills[0]
    assert fill.fill_id == "intent-1:0"
    assert fill.intent_id == "intent-1"
    assert fill.quantity == Decimal(4)
    assert fill.price == Decimal("0.40")
    assert fill.fee == Decimal("0.0192")
    assert fill.filled_at == result.executed_at
    assert fill.latency_ms == Decimal(1000)
    assert fill.status == "filled"


def test_partial_fill_walks_multiple_levels_and_reports_the_unfilled_remainder(now):
    asks = {"0.40": "2", "0.45": "3"}
    result = make_executor().execute(
        make_intent(now, quantity="10"), now, make_book(now, asks=asks), make_schedule(),
    )

    assert result.status is ExecutionStatus.PARTIAL
    assert result.filled_quantity == Decimal(5)
    assert result.unfilled_quantity == Decimal(5)
    # (0.40*2 + 0.45*3) / 5 = 2.15 / 5 = 0.43
    assert result.average_price == Decimal("0.43")
    # (2 * 0.02*0.40*0.60) + (3 * 0.02*0.45*0.55) = 0.0096 + 0.01485 = 0.02445
    assert result.total_fee == Decimal("0.02445")
    assert result.best_price == Decimal("0.40")
    assert result.worst_price == Decimal("0.45")
    assert result.depth_slippage == Decimal("0.03")
    assert [fill.price for fill in result.fills] == [Decimal("0.40"), Decimal("0.45")]
    assert [fill.quantity for fill in result.fills] == [Decimal(2), Decimal(3)]
    assert [fill.fee for fill in result.fills] == [Decimal("0.0096"), Decimal("0.01485")]
    assert all(fill.status == "partial" for fill in result.fills)
    assert result.reason is None


def test_no_fill_when_no_level_is_within_the_price_cap(now):
    result = make_executor().execute(
        make_intent(now, limit_price="0.50"), now, make_book(now, asks={"0.60": "10"}), make_schedule(),
    )

    assert result.status is ExecutionStatus.NO_FILL
    assert result.reason is ExecutionReason.NO_LIQUIDITY
    assert result.fills == []
    assert result.filled_quantity == Decimal(0)
    assert result.unfilled_quantity == Decimal(4)
    assert result.average_price is None
    assert result.total_fee == Decimal(0)
    assert result.best_price is None and result.worst_price is None
    assert result.depth_slippage is None


def test_walk_stops_at_the_price_cap_and_leaves_deeper_levels_untouched(now):
    asks = {"0.40": "1", "0.49": "5", "0.51": "10"}
    result = make_executor().execute(
        make_intent(now, quantity="10", limit_price="0.50"), now, make_book(now, asks=asks), make_schedule(),
    )

    assert result.status is ExecutionStatus.PARTIAL
    assert result.filled_quantity == Decimal(6)
    assert result.unfilled_quantity == Decimal(4)
    # (0.40*1 + 0.49*5) / 6 = 2.85 / 6 = 0.475; the 0.51 level is above the cap.
    assert result.average_price == Decimal("0.475")
    assert result.best_price == Decimal("0.40")
    assert result.worst_price == Decimal("0.49")
    assert result.depth_slippage == Decimal("0.075")
    assert [fill.price for fill in result.fills] == [Decimal("0.40"), Decimal("0.49")]


def test_sell_execution_walks_bids_down_to_the_price_cap(now):
    bids = {"0.60": "2", "0.55": "3"}
    book = make_book(now, asks={"0.99": "1"})
    book = book.model_copy(update={"snapshot": BookSnapshot(token_id="yes-token", sequence=1, bids=bids, asks={})})
    intent = make_intent(now, side="sell", quantity="4", limit_price="0.50")

    result = make_executor().execute(intent, now, book, make_schedule())

    assert result.status is ExecutionStatus.FILLED
    assert result.filled_quantity == Decimal(4)
    assert result.unfilled_quantity == Decimal(0)
    # (0.60*2 + 0.55*2) / 4 = 2.30 / 4 = 0.575
    assert result.average_price == Decimal("0.575")
    assert result.best_price == Decimal("0.60")
    assert result.worst_price == Decimal("0.55")
    # best bid consumed (0.60) minus average (0.575)
    assert result.depth_slippage == Decimal("0.025")
    # (2 * 0.02*0.60*0.40) + (2 * 0.02*0.55*0.45) = 0.0096 + 0.0099 = 0.0195
    assert result.total_fee == Decimal("0.0195")


# --- latency ----------------------------------------------------------------------


def test_execution_timestamp_is_decision_time_plus_configured_latency(now):
    executor = make_executor(latency_ms=2500)
    result = executor.execute(make_intent(now), now, make_book(now), make_schedule())

    assert result.executed_at == now + timedelta(milliseconds=2500)
    assert result.latency_ms == Decimal(2500)
    assert result.fills[0].latency_ms == Decimal(2500)
    assert result.fills[0].filled_at == now + timedelta(milliseconds=2500)


def test_execution_prices_off_the_execution_time_book_not_the_decision_time_book(now):
    decision_book = make_book(now, asks={"0.30": "10"})
    execution_book = make_book(now + timedelta(milliseconds=1000), asks={"0.55": "10"})

    result = make_executor().execute(make_intent(now, limit_price="0.60"), now, execution_book, make_schedule())

    # The decision-time quote (0.30) is never used; only the book handed in for
    # the execution instant prices the fill.
    assert decision_book.snapshot is not None
    assert result.average_price == Decimal("0.55")
    assert result.executed_at == now + timedelta(milliseconds=1000)
    assert result.fills[0].price == Decimal("0.55")


def test_book_fresh_at_decision_time_but_stale_at_execution_time_is_rejected(now):
    stale_at_execution = make_book(
        now, asks={"0.40": "10"},
        provider_timestamp=now - timedelta(seconds=4),
        received_timestamp=now - timedelta(seconds=4),
    )
    executor = make_executor(latency_ms=2000, max_book_age_seconds=5)

    result = executor.execute(make_intent(now), now, stale_at_execution, make_schedule())

    # 4 seconds old at decision time (fresh) but 6 seconds old at execution (limit 5).
    assert rejection(result) is ExecutionReason.STALE_BOOK
    assert result.filled_quantity == Decimal(0)
    assert result.unfilled_quantity == Decimal(4)


def test_book_exactly_at_the_maximum_age_is_still_accepted(now):
    on_boundary = make_book(
        now, asks={"0.40": "10"},
        provider_timestamp=now - timedelta(seconds=4),
        received_timestamp=now - timedelta(seconds=4),
    )
    executor = make_executor(latency_ms=1000, max_book_age_seconds=5)

    result = executor.execute(make_intent(now), now, on_boundary, make_schedule())

    # 4s old + 1s latency = exactly the 5s limit at execution time (at-limit accepts).
    assert result.status is ExecutionStatus.FILLED
    assert result.filled_quantity == Decimal(4)


# --- fees -------------------------------------------------------------------------


def test_fee_matches_the_published_formula_with_the_market_schedule(now):
    schedule = make_schedule(rate="0.025", version="provider:250")
    result = make_executor().execute(make_intent(now), now, make_book(now), schedule)

    # 4 * 0.025 * 0.40 * (1 - 0.40) = 0.024
    assert result.total_fee == Decimal("0.024")
    fill = result.fills[0]
    assert fill.fee == Decimal("0.024")
    assert fill.fee_schedule == {
        "rate": "0.025", "formula": SCHEDULE_FORMULA, "currency": "USD",
        "metadata": {"version": "provider:250"},
    }


def test_zero_rate_schedule_records_zero_fees_and_still_fills(now):
    result = make_executor().execute(
        make_intent(now), now, make_book(now), make_schedule(rate="0", version="provider:0"),
    )

    assert result.status is ExecutionStatus.FILLED
    assert result.total_fee == Decimal(0)
    assert result.fills[0].fee == Decimal(0)
    assert result.fills[0].fee_schedule is not None
    assert result.fills[0].fee_schedule["rate"] == "0"


def test_unknown_fee_schedule_is_rejected_without_fills(now):
    result = make_executor().execute(
        make_intent(now), now, make_book(now), UnknownFee(reason="provider fee metadata is absent"),
    )

    assert rejection(result) is ExecutionReason.UNKNOWN_FEE
    assert result.filled_quantity == Decimal(0)
    assert result.unfilled_quantity == Decimal(4)
    assert result.total_fee == Decimal(0)


# --- expiry -----------------------------------------------------------------------


def test_attempt_after_intent_expiry_fills_nothing(now):
    intent = make_intent(now, expires_at=now + timedelta(seconds=1))
    executor = make_executor(latency_ms=2000)

    result = executor.execute(intent, now, make_book(now), make_schedule())

    assert result.status is ExecutionStatus.EXPIRED
    assert result.reason is ExecutionReason.EXPIRED
    assert result.fills == []
    assert result.filled_quantity == Decimal(0)
    assert result.unfilled_quantity == Decimal(4)
    assert result.executed_at == now + timedelta(milliseconds=2000)
    assert result.executed_at > intent.expires_at


def test_attempt_exactly_at_expiry_still_fills(now):
    intent = make_intent(now, expires_at=now + timedelta(seconds=1))
    executor = make_executor(latency_ms=1000)

    result = executor.execute(intent, now, make_book(now), make_schedule())

    assert result.executed_at == intent.expires_at
    assert result.status is ExecutionStatus.FILLED


def test_partial_remainder_cannot_be_filled_by_a_second_attempt(now):
    executor = make_executor()
    intent = make_intent(now, quantity="10")
    asks = {"0.40": "2", "0.45": "3"}
    first = executor.execute(intent, now, make_book(now, asks=asks), make_schedule())
    assert first.status is ExecutionStatus.PARTIAL

    second = executor.execute(intent, now, make_book(now, asks={"0.40": "100"}), make_schedule())

    # V1 never passively fills or re-quotes the unfilled remainder.
    assert rejection(second) is ExecutionReason.DUPLICATE_ATTEMPT
    assert second.filled_quantity == Decimal(0)
    assert second.unfilled_quantity == Decimal(10)


# --- book validity at execution time ----------------------------------------------


def test_missing_book_snapshot_is_rejected(now):
    result = make_executor().execute(make_intent(now), now, make_book(now, snapshot=None), make_schedule())
    assert rejection(result) is ExecutionReason.MISSING_BOOK


def test_book_without_a_receipt_timestamp_is_rejected(now):
    result = make_executor().execute(
        make_intent(now), now, make_book(now, received_timestamp=None), make_schedule(),
    )
    assert rejection(result) is ExecutionReason.MISSING_BOOK


def test_disconnected_feed_is_rejected(now):
    result = make_executor().execute(
        make_intent(now), now, make_book(now, connected=False), make_schedule(),
    )
    assert rejection(result) is ExecutionReason.FEED_DISCONNECTED


def test_unsynchronized_feed_is_rejected(now):
    result = make_executor().execute(
        make_intent(now), now, make_book(now, synchronized=False), make_schedule(),
    )
    assert rejection(result) is ExecutionReason.FEED_UNSYNCED


def test_book_dated_in_the_future_at_execution_time_is_rejected(now):
    future = make_book(now, provider_timestamp=now + timedelta(seconds=30))
    result = make_executor(latency_ms=1000).execute(make_intent(now), now, future, make_schedule())
    assert rejection(result) is ExecutionReason.STALE_BOOK


def test_stale_book_rejection_is_not_recorded_as_an_attempt(now):
    executor = make_executor()
    intent = make_intent(now)
    rejected = executor.execute(intent, now, make_book(now, snapshot=None), make_schedule())
    assert rejected.status is ExecutionStatus.REJECTED

    retried = executor.execute(intent, now, make_book(now), make_schedule())
    assert retried.status is ExecutionStatus.FILLED


def test_book_for_another_token_is_a_programming_error(now):
    with pytest.raises(ValueError, match="does not match intent token"):
        make_executor().execute(make_intent(now), now, make_book(now, token_id="no-token"), make_schedule())


def test_decision_time_must_match_the_intent_decision_time(now):
    with pytest.raises(ValueError, match="decision_time"):
        make_executor().execute(
            make_intent(now), now + timedelta(seconds=1), make_book(now), make_schedule(),
        )


def test_decision_time_must_be_timezone_aware(now):
    with pytest.raises(ValueError, match="timezone-aware"):
        make_executor().execute(make_intent(now), datetime(2026, 10, 8, 12), make_book(now), make_schedule())  # noqa: DTZ001


# --- pair coordination -------------------------------------------------------------


def test_second_attempt_of_a_consumed_intent_is_refused(now):
    executor = make_executor()
    intent = make_intent(now)
    assert executor.execute(intent, now, make_book(now), make_schedule()).status is ExecutionStatus.FILLED

    duplicate = executor.execute(intent, now, make_book(now, asks={"0.40": "100"}), make_schedule())

    assert rejection(duplicate) is ExecutionReason.DUPLICATE_ATTEMPT
    assert duplicate.filled_quantity == Decimal(0)


def test_second_live_pair_for_the_same_opportunity_is_refused(now):
    executor = make_executor()
    leg_yes, _ = paired_intents(now)
    assert executor.execute(leg_yes, now, make_book(now), make_schedule()).status is ExecutionStatus.FILLED

    reissued = make_intent(
        now, intent_id="opp-1:yes-token:again",
        risk_constraints={"pair_id": "pair-2", "opportunity_id": "opp-1"},
    )
    result = executor.execute(reissued, now, make_book(now), make_schedule())

    assert rejection(result) is ExecutionReason.PAIR_IN_FLIGHT


def test_the_other_leg_of_the_same_pair_is_allowed_in_flight(now):
    executor = make_executor()
    leg_yes, leg_no = paired_intents(now)
    assert executor.execute(leg_yes, now, make_book(now), make_schedule()).status is ExecutionStatus.FILLED

    other = executor.execute(
        leg_no, now, make_book(now, token_id="no-token"), make_schedule(),
    )

    assert other.status is ExecutionStatus.FILLED
    assert other.fills[0].token_id == "no-token"


def test_a_pair_reissued_after_the_first_pair_expired_is_allowed(now):
    executor = make_executor(latency_ms=1000)
    short_lived = paired_intents(now, expires_at=now + timedelta(seconds=1))
    assert executor.execute(short_lived[0], now, make_book(now), make_schedule()).status is ExecutionStatus.FILLED

    later = now + timedelta(seconds=4)
    reissued = make_intent(
        later, intent_id="opp-1:yes-token:again", expires_at=now + timedelta(seconds=30),
        risk_constraints={"pair_id": "pair-2", "opportunity_id": "opp-1"},
    )
    result = executor.execute(reissued, later, make_book(now + timedelta(seconds=5)), make_schedule())

    assert result.status is ExecutionStatus.FILLED


# --- result contract and determinism ----------------------------------------------


def test_execution_result_rejects_inconsistent_totals(now):
    with pytest.raises(ValidationError):
        ExecutionResult(
            intent_id="intent-1", status=ExecutionStatus.FILLED, decision_at=now,
            executed_at=now + timedelta(milliseconds=1000), latency_ms=Decimal(1000),
            requested_quantity=Decimal(4), filled_quantity=Decimal(3),
            unfilled_quantity=Decimal(1), average_price=Decimal("0.4"),
        )


def test_identical_inputs_produce_identical_results(now):
    intent = make_intent(now, quantity="10")
    asks = {"0.40": "2", "0.45": "3"}
    first = make_executor().execute(intent, now, make_book(now, asks=asks), make_schedule())
    second = make_executor().execute(intent, now, make_book(now, asks=asks), make_schedule())

    assert first == second
    assert [fill.fill_id for fill in first.fills] == [fill.fill_id for fill in second.fills]


# --- price cap at-limit boundaries -------------------------------------------------

def test_a_buy_level_exactly_at_the_price_cap_fills(now):
    intent = make_intent(now, limit_price="0.40", quantity="4")
    result = make_executor().execute(intent, now, make_book(now, asks={"0.40": "10"}), make_schedule())

    assert result.status is ExecutionStatus.FILLED
    assert result.filled_quantity == Decimal(4)
    assert result.average_price == Decimal("0.40")


def test_a_sell_level_exactly_at_the_price_cap_fills(now):
    intent = make_intent(now, side="sell", limit_price="0.40", quantity="4")
    result = make_executor().execute(
        intent, now, make_book(now, asks={}, bids={"0.40": "10"}), make_schedule(),
    )

    assert result.status is ExecutionStatus.FILLED
    assert result.filled_quantity == Decimal(4)
    assert result.average_price == Decimal("0.40")


def test_expired_attempts_are_pruned_from_the_in_flight_guard(now):
    executor = make_executor()
    executor.execute(make_intent(now), now, make_book(now), make_schedule())
    assert "intent-1" in executor.consumed_intent_ids

    later = now + timedelta(seconds=31)
    executor.execute(
        make_intent(later, intent_id="intent-2", expires_at=later + timedelta(seconds=30)),
        later, make_book(later), make_schedule(),
    )

    assert "intent-1" not in executor.consumed_intent_ids
    assert "intent-2" in executor.consumed_intent_ids
