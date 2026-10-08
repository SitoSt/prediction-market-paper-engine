import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal, getcontext

import pytest

from prediction_engine.domain import BookDelta, BookSnapshot, Fill, Market, MarketEvent, Opportunity, OrderIntent, StrategyRun
from prediction_engine.risk import RiskDecision, RiskReason
from prediction_engine.storage import BookRepository, Database, EventRepository, LedgerRepository, MarketRepository, OpportunityRepository, ReferencePriceRepository, RiskDecisionRepository


@pytest.fixture
def now():
    return datetime(2026, 10, 8, 12, tzinfo=UTC)


@pytest.fixture
def database(tmp_path):
    database = Database.open(tmp_path / "paper.sqlite3")
    yield database
    database.close()


def event(event_id: str, provider_timestamp: datetime, received_timestamp: datetime, sequence: int):
    return MarketEvent(
        event_id=event_id,
        event_type="book_delta",
        raw_payload={"market_id": "market-1", "price": "0.123456789123456789"},
        provider_timestamp=provider_timestamp,
        received_timestamp=received_timestamp,
        source="public-ws",
        schema_version="1",
        sequence=sequence,
    )


def intent(now: datetime, intent_id: str = "intent-1"):
    return OrderIntent(
        intent_id=intent_id, market_id="market-1", token_id="yes-token", outcome="Yes", side="buy",
        quantity="2", limit_price="0.5", decision_at=now, expires_at=now + timedelta(seconds=30),
    )


def sell_intent(now: datetime):
    return OrderIntent(
        intent_id="sell-intent", market_id="market-1", token_id="yes-token", outcome="Yes", side="sell",
        quantity="2", limit_price="0.5", decision_at=now, expires_at=now + timedelta(seconds=30),
    )


def fill(now: datetime, fill_id: str = "fill-1"):
    return Fill(
        fill_id=fill_id, intent_id="intent-1", market_id="market-1", token_id="yes-token",
        quantity="2", price="0.123456789123456789", fee="0.000000000000000001", filled_at=now, latency_ms="0",
    )


def run(now: datetime, run_id: str = "run-1"):
    return StrategyRun(
        run_id=run_id, strategy="complete-set", strategy_version="1", started_at=now,
        bankroll="50", status="running",
    )


def opportunity(now: datetime):
    return Opportunity(
        opportunity_id="complete-set-abc123", market_id="market-1", strategy="complete_set",
        observed_at=now, gross_edge="1", net_edge="0.9", size="2", causal_event_id="event-1",
        costs={"fees": "0.1"},
    )


def test_open_migrates_current_schema_and_reopens_existing_database(tmp_path, now):
    path = tmp_path / "paper.sqlite3"
    first = Database.open(path)
    assert first.schema_version == 4
    first.close()

    reopened = Database.open(path)
    assert reopened.schema_version == 4
    assert "raw_events" in reopened.table_names()
    assert "risk_decisions" in reopened.table_names()
    reopened.close()


def test_event_append_is_idempotent_and_retains_original_timestamps(database, now):
    events = EventRepository(database)
    source_event = event("event-1", now - timedelta(seconds=5), now, 7)

    assert events.append(source_event) is True
    assert events.append(source_event) is False

    stored = list(events.iter_range(now - timedelta(minutes=1), now + timedelta(minutes=1)))
    assert stored == [source_event]


def test_event_without_provider_id_is_idempotent_by_stable_event_content(database, now):
    events = EventRepository(database)
    source_event = event("temporary", now - timedelta(seconds=5), now, 7).model_copy(update={"event_id": None})

    assert events.append(source_event) is True
    assert events.append(source_event) is False
    assert list(events.iter_range(now - timedelta(minutes=1), now + timedelta(minutes=1))) == [source_event]


def test_anonymous_event_retry_with_new_receive_time_is_idempotent(database, now):
    events = EventRepository(database)
    original = event("temporary", now - timedelta(seconds=5), now, 7).model_copy(update={"event_id": None})
    retry = original.model_copy(update={"received_timestamp": now + timedelta(seconds=2)})

    assert events.append(original) is True
    assert events.append(retry) is False
    assert list(events.iter_range(now - timedelta(minutes=1), now + timedelta(minutes=1))) == [original]


def test_event_replay_orders_provider_time_then_sequence_then_receive_time(database, now):
    events = EventRepository(database)
    events.append(event("late-sequence", now, now + timedelta(seconds=2), 2))
    events.append(event("early-sequence", now, now + timedelta(seconds=3), 1))
    events.append(event("later-provider", now + timedelta(seconds=1), now + timedelta(seconds=1), 0))

    replay = list(events.iter_range(now - timedelta(seconds=1), now + timedelta(seconds=2)))
    assert [item.event_id for item in replay] == ["early-sequence", "late-sequence", "later-provider"]


def test_fill_record_is_idempotent_and_preserves_decimal_text(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    ledger.record_intent("run-1", intent(now))

    assert ledger.record_fill("run-1", fill(now)) is True
    assert ledger.record_fill("run-1", fill(now)) is False

    loaded = ledger.load_run("run-1")
    assert loaded.fills == [fill(now)]
    assert loaded.positions[0].quantity == Decimal("2")
    assert loaded.positions[0].cost_basis == Decimal("0.1234567891234567895")


def test_position_cost_basis_uses_storage_decimal_policy_not_caller_context(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    ledger.record_intent("run-1", intent(now))
    original_precision = getcontext().prec
    try:
        getcontext().prec = 6
        ledger.record_fill("run-1", fill(now))
    finally:
        getcontext().prec = original_precision

    assert ledger.load_run("run-1").positions[0].cost_basis == Decimal("0.1234567891234567895")


def test_failed_fill_rolls_back_fill_and_position(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    ledger.record_intent("run-1", sell_intent(now))

    invalid_fill = fill(now, "fill-rollback").model_copy(update={"intent_id": "sell-intent"})
    with pytest.raises(ValueError, match="exceeds open paper position"):
        ledger.record_fill("run-1", invalid_fill)

    loaded = ledger.load_run("run-1")
    assert loaded.fills == []
    assert loaded.positions == []


def test_checkpoint_backup_and_recovery_preserve_committed_ledger(tmp_path, now):
    path = tmp_path / "paper.sqlite3"
    database = Database.open(path)
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    ledger.record_intent("run-1", intent(now))
    ledger.record_fill("run-1", fill(now))
    backup = database.backup(tmp_path / "backup.sqlite3")
    database.checkpoint()
    database.close()

    recovered = Database.open(backup)
    assert recovered.schema_version == 4
    assert LedgerRepository(recovered).load_run("run-1").fills == [fill(now)]
    recovered.close()


def test_market_book_and_reference_projections_store_decimal_as_text(database, now):
    market = Market(
        market_id="market-1", token_ids=["yes-token", "no-token"], outcomes=["Yes", "No"], title="Market",
        rules="Rules", resolution_source="oracle", tick_size="0.01", minimum_size="1", status="open",
    )
    MarketRepository(database).upsert(market)
    books = BookRepository(database)
    books.record_snapshot("market-1", BookSnapshot(token_id="yes-token", sequence=10, bids={"0.123456789123456789": "2"}), now, now, "event-1")
    books.record_delta("market-1", BookDelta(token_id="yes-token", sequence=11, side="ask", price="0.987654321987654321", size="3"), now, now, "event-2")
    references = ReferencePriceRepository(database)
    references.record("BTC/USD", "chainlink", "spot", Decimal("12345.123456789123456789"), now, now)

    assert database.connection.execute("SELECT typeof(price) FROM reference_prices").fetchone()[0] == "text"
    assert database.connection.execute("SELECT COUNT(*) FROM book_snapshots").fetchone()[0] == 1
    assert database.connection.execute("SELECT COUNT(*) FROM book_deltas").fetchone()[0] == 1


def test_v2_schema_is_migrated_to_v3_with_risk_decisions(tmp_path):
    path = tmp_path / "paper.sqlite3"
    database = Database.open(path)
    database.connection.execute("DROP TABLE risk_decisions")
    database.connection.execute("DELETE FROM schema_migrations WHERE version >= 3")
    database.close()

    reopened = Database.open(path)
    # The v3 step runs (risk_decisions returns) and the chain continues to the current version.
    assert reopened.schema_version == 4
    assert "risk_decisions" in reopened.table_names()
    versions = [row[0] for row in reopened.connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4]
    reopened.close()


def test_risk_decisions_round_trip_with_stable_reason_codes(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    decisions = RiskDecisionRepository(database)

    allowed = RiskDecision(intent_id="intent-1", market_id="market-1", allowed=True, evaluated_at=now)
    rejected = RiskDecision(
        intent_id="intent-2", market_id="market-1", allowed=False, reason=RiskReason.UNKNOWN_FEE,
        detail="provider fee metadata is absent", evaluated_at=now + timedelta(seconds=1),
    )
    assert decisions.record("run-1", allowed) is True
    assert decisions.record("run-1", rejected) is True
    assert decisions.list_decisions("run-1") == [allowed, rejected]

    row = database.connection.execute(
        "SELECT allowed, reason_code, intent_id FROM risk_decisions WHERE intent_id = ?", ("intent-2",)
    ).fetchone()
    assert row["allowed"] == 0
    assert row["reason_code"] == "unknown_fee"
    assert database.connection.execute("SELECT COUNT(*) FROM intents").fetchone()[0] == 0


def test_deterministic_ids_are_run_scoped_for_opportunities_and_intents(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now, "run-A"))
    ledger.record_run(run(now, "run-B"))
    opportunities = OpportunityRepository(database)
    shared_opportunity = opportunity(now)
    shared_intent = intent(now)

    assert opportunities.record("run-A", shared_opportunity) is True
    assert opportunities.record("run-B", shared_opportunity) is True
    assert ledger.record_intent("run-A", shared_intent) is True
    assert ledger.record_intent("run-B", shared_intent) is True

    assert ledger.load_run("run-A").intents == [shared_intent]
    assert ledger.load_run("run-B").intents == [shared_intent]
    for run_id in ("run-A", "run-B"):
        stored = database.connection.execute(
            "SELECT opportunity_json FROM opportunities WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert [Opportunity.model_validate_json(row["opportunity_json"]) for row in stored] == [shared_opportunity]


def test_duplicate_records_within_the_same_run_stay_idempotent(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    opportunities = OpportunityRepository(database)

    assert opportunities.record("run-1", opportunity(now)) is True
    assert opportunities.record("run-1", opportunity(now)) is False
    assert ledger.record_intent("run-1", intent(now)) is True
    assert ledger.record_intent("run-1", intent(now)) is False

    assert database.connection.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1
    assert database.connection.execute("SELECT COUNT(*) FROM intents").fetchone()[0] == 1


def test_cross_run_fill_attaches_to_its_own_run_intent(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now, "run-A"))
    ledger.record_run(run(now, "run-B"))
    ledger.record_intent("run-A", intent(now))
    ledger.record_intent("run-B", intent(now))

    assert ledger.record_fill("run-A", fill(now)) is True
    assert ledger.record_fill("run-B", fill(now)) is True
    assert ledger.record_fill("run-A", fill(now)) is False
    assert ledger.record_fill("run-B", fill(now)) is False

    for run_id in ("run-A", "run-B"):
        loaded = ledger.load_run(run_id)
        assert [item.intent_id for item in loaded.fills] == ["intent-1"]
        assert loaded.positions[0].quantity == Decimal(2)


def test_fill_for_an_intent_unknown_to_the_run_still_fails_loudly(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now, "run-A"))
    ledger.record_intent("run-A", intent(now))

    with pytest.raises(ValueError, match="unknown intent for run run-B: intent-1"):
        ledger.record_fill("run-B", fill(now))


def test_v3_schema_is_migrated_to_v4_with_run_scoped_primary_keys(tmp_path):
    path = tmp_path / "paper.sqlite3"
    database = Database.open(path)
    assert database.schema_version == 4
    connection = database.connection
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.executescript(
        """
        DROP TABLE fills;
        DROP TABLE intents;
        DROP TABLE opportunities;
        CREATE TABLE opportunities (
            opportunity_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES runs(run_id),
            market_id TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            opportunity_json TEXT NOT NULL
        );
        CREATE INDEX opportunities_run_time_idx ON opportunities(run_id, observed_at);
        CREATE INDEX opportunities_market_time_idx ON opportunities(market_id, observed_at);
        CREATE TABLE intents (
            intent_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES runs(run_id),
            market_id TEXT NOT NULL,
            token_id TEXT NOT NULL,
            decision_at TEXT NOT NULL,
            intent_json TEXT NOT NULL
        );
        CREATE INDEX intents_run_time_idx ON intents(run_id, decision_at);
        CREATE INDEX intents_market_time_idx ON intents(market_id, decision_at);
        CREATE TABLE fills (
            fill_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES runs(run_id),
            intent_id TEXT NOT NULL REFERENCES intents(intent_id),
            market_id TEXT NOT NULL,
            token_id TEXT NOT NULL,
            filled_at TEXT NOT NULL,
            quantity TEXT NOT NULL,
            price TEXT NOT NULL,
            fee TEXT NOT NULL,
            fill_json TEXT NOT NULL
        );
        CREATE INDEX fills_run_time_idx ON fills(run_id, filled_at);
        CREATE INDEX fills_market_time_idx ON fills(market_id, filled_at);
        INSERT INTO runs VALUES ('run-legacy', 's', '1', '2026-10-08T12:00:00+00:00', NULL, '50', 'running', '{}', NULL, '2026-10-08T12:00:00+00:00');
        INSERT INTO opportunities VALUES ('opp-1', 'run-legacy', 'market-1', '2026-10-08T12:00:00+00:00', '{"opp": 1}');
        INSERT INTO intents VALUES ('intent-1', 'run-legacy', 'market-1', 'yes-token', '2026-10-08T12:00:00+00:00', '{"intent": 1}');
        INSERT INTO fills VALUES ('fill-1', 'run-legacy', 'intent-1', 'market-1', 'yes-token', '2026-10-08T12:00:00+00:00', '2', '0.5', '0', '{"fill": 1}');
        DELETE FROM schema_migrations WHERE version = 4;
        """
    )
    connection.execute("PRAGMA foreign_keys = ON")
    database.close()

    reopened = Database.open(path)
    assert reopened.schema_version == 4
    versions = [row[0] for row in reopened.connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4]
    assert reopened.connection.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1
    assert reopened.connection.execute("SELECT COUNT(*) FROM intents").fetchone()[0] == 1
    assert reopened.connection.execute("SELECT COUNT(*) FROM fills").fetchone()[0] == 1

    reopened.connection.execute(
        "INSERT INTO runs VALUES ('run-2', 's', '1', '2026-10-08T12:00:00+00:00', NULL, '50', 'running', '{}', NULL, '2026-10-08T12:00:00+00:00')"
    )
    reopened.connection.execute(
        "INSERT INTO opportunities VALUES ('opp-1', 'run-2', 'market-1', '2026-10-08T12:00:00+00:00', '{}')"
    )
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        reopened.connection.execute(
            "INSERT INTO opportunities VALUES ('opp-1', 'run-2', 'market-1', '2026-10-08T12:00:00+00:00', '{}')"
        )
    reopened.close()


def test_replay_round_trip_stores_the_same_outputs_under_a_second_run(database, now):
    ledger = LedgerRepository(database)
    opportunities = OpportunityRepository(database)
    ledger.record_run(run(now, "run-A"))
    ledger.record_run(run(now, "run-B"))
    replayed_opportunity = opportunity(now)
    replayed_intent = intent(now)

    for run_id in ("run-A", "run-B"):
        assert opportunities.record(run_id, replayed_opportunity) is True
        assert ledger.record_intent(run_id, replayed_intent) is True
        assert ledger.record_fill(run_id, fill(now)) is True

    loaded_b = ledger.load_run("run-B")
    assert loaded_b.intents == [replayed_intent]
    assert loaded_b.fills == [fill(now)]
    assert loaded_b.positions[0].quantity == Decimal(2)
    assert loaded_b.positions[0].cost_basis == Decimal("0.1234567891234567895")
