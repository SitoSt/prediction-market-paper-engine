from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from prediction_engine.domain import BookSnapshot, FeeSchedule, OrderIntent, StrategyRun
from prediction_engine.execution import ExecutionStatus, PaperExecutor
from prediction_engine.risk import BookObservation
from prediction_engine.storage import Database, LedgerRepository
from prediction_engine.venues.polymarket import taker_fee

SCHEDULE_FORMULA = "shares * rate * p * (1-p)"


@pytest.fixture
def now():
    return datetime(2026, 10, 8, 12, tzinfo=UTC)


@pytest.fixture
def database(tmp_path):
    database = Database.open(tmp_path / "paper.sqlite3")
    yield database
    database.close()


@pytest.fixture
def ledger(database):
    return LedgerRepository(database)


def make_schedule(rate: str = "0.02", version: str = "provider:200") -> FeeSchedule:
    return FeeSchedule(rate=rate, formula=SCHEDULE_FORMULA, metadata={"version": version})


def make_executor(latency_ms: int = 1000, max_book_age_seconds: float = 5) -> PaperExecutor:
    return PaperExecutor(latency_ms=latency_ms, max_book_age_seconds=max_book_age_seconds)


def make_intent(now, **overrides) -> OrderIntent:
    token_id = overrides.get("token_id", "yes-token")
    fields = {
        "intent_id": "intent-1", "market_id": "market-1", "token_id": token_id, "outcome": "Yes",
        "side": "buy", "quantity": "4", "limit_price": "0.50", "decision_at": now,
        "expires_at": now + timedelta(seconds=30), "risk_constraints": {},
    }
    fields.update(overrides)
    return OrderIntent(**fields)


def make_book(now, token_id: str = "yes-token", asks=None) -> BookObservation:
    return BookObservation(
        market_id="market-1", token_id=token_id,
        snapshot=BookSnapshot(token_id=token_id, sequence=1, bids={}, asks=asks if asks is not None else {"0.40": "10"}),
        provider_timestamp=now, received_timestamp=now, connected=True, synchronized=True,
    )


def funded_run(ledger, now, cash: str = "50"):
    ledger.record_run(StrategyRun(
        run_id="run-1", strategy="complete-set", strategy_version="1", started_at=now, bankroll=cash, status="running",
    ))
    ledger.open_portfolio("run-1", Decimal(cash))


def test_one_leg_fill_is_recorded_as_exposed_and_never_synthetically_completed(ledger, now):
    funded_run(ledger, now)
    constraints = {"pair_id": "pair-1", "opportunity_id": "opp-1"}
    yes = make_intent(now, intent_id="pair-1:yes-token", risk_constraints=dict(constraints))
    no = make_intent(
        now, intent_id="pair-1:no-token", token_id="no-token", outcome="No",
        risk_constraints=dict(constraints),
    )
    ledger.record_intent("run-1", yes)
    ledger.record_intent("run-1", no)
    executor = make_executor()

    yes_result = executor.execute(yes, now, make_book(now), make_schedule())
    assert yes_result.status is ExecutionStatus.FILLED
    for fill in yes_result.fills:
        ledger.record_fill("run-1", fill)

    position = {item.token_id: item for item in ledger.load_run("run-1").positions}
    assert position["yes-token"].exposed is True
    assert "no-token" not in position
    assert ledger.portfolio("run-1").reserved == Decimal("1.6192")

    no_result = executor.execute(no, now, make_book(now, "no-token", asks={}), make_schedule())
    assert no_result.status is ExecutionStatus.NO_FILL
    assert no_result.fills == []
    assert {item.token_id for item in ledger.load_run("run-1").positions} == {"yes-token"}
    assert ledger.portfolio("run-1").reserved == Decimal("1.6192")


def test_replaying_the_same_execution_after_restart_is_idempotent(ledger, now):
    funded_run(ledger, now)
    intent = make_intent(now)
    ledger.record_intent("run-1", intent)

    first = make_executor().execute(intent, now, make_book(now), make_schedule())
    assert first.status is ExecutionStatus.FILLED
    for fill in first.fills:
        assert ledger.record_fill("run-1", fill) is True
    cash_after_first = ledger.portfolio("run-1").cash
    quantity_after_first = ledger.load_run("run-1").positions[0].quantity

    replayed = make_executor().execute(intent, now, make_book(now), make_schedule())
    assert [fill.fill_id for fill in replayed.fills] == [fill.fill_id for fill in first.fills]
    for fill in replayed.fills:
        assert ledger.record_fill("run-1", fill) is False

    assert ledger.portfolio("run-1").cash == cash_after_first
    assert ledger.load_run("run-1").positions[0].quantity == quantity_after_first
    assert len(ledger.load_run("run-1").fills) == len(first.fills)


def test_fee_schedule_round_trips_through_the_ledger(ledger, now):
    funded_run(ledger, now)
    intent = make_intent(now)
    ledger.record_intent("run-1", intent)
    schedule = make_schedule(rate="0.02")

    result = make_executor().execute(intent, now, make_book(now), schedule)
    expected_fee = taker_fee(Decimal(4), Decimal("0.40"), schedule)
    assert result.total_fee == expected_fee
    for fill in result.fills:
        ledger.record_fill("run-1", fill)

    loaded = ledger.load_run("run-1")
    assert loaded.fills[0].fee_schedule == schedule.model_dump(mode="json")
    assert loaded.fills[0].fee == expected_fee
    expected_cost = (Decimal(4) * Decimal("0.40")) + expected_fee
    assert ledger.portfolio("run-1").cash == Decimal(50) - expected_cost


def test_execution_ledger_and_resolution_ignore_a_hostile_decimal_context(ledger, now):
    funded_run(ledger, now)
    intent = make_intent(now)
    ledger.record_intent("run-1", intent)
    schedule = make_schedule(rate="0.02")

    with localcontext() as context:
        context.prec = 1
        result = make_executor().execute(intent, now, make_book(now), schedule)
        for fill in result.fills:
            ledger.record_fill("run-1", fill)
        payout = ledger.resolve_market("run-1", "market-1", "yes-token", now + timedelta(hours=1))

    assert result.total_fee == Decimal("0.0192")
    assert result.average_price == Decimal("0.40")
    assert payout == Decimal(4)
    assert ledger.portfolio("run-1").cash == Decimal(50) - Decimal("1.6192") + Decimal(4)
    assert ledger.load_run("run-1").positions[0].realized_pnl == Decimal("2.3808")
