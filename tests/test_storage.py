import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal, getcontext

import pytest

from prediction_engine.domain import (
    BookDelta,
    BookSnapshot,
    Fill,
    Market,
    MarketEvent,
    Opportunity,
    OrderIntent,
    StrategyRun,
)
from prediction_engine.risk import RiskDecision, RiskReason
from prediction_engine.storage import (
    BookRepository,
    Database,
    EventRepository,
    LedgerRepository,
    MarketRepository,
    OpportunityRepository,
    ReferencePriceRepository,
    RiskDecisionRepository,
)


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


def funded(ledger: LedgerRepository, now: datetime, run_id: str = "run-1", cash: str = "50"):
    ledger.record_run(run(now, run_id))
    ledger.open_portfolio(run_id, Decimal(cash))


def buy_fill(now: datetime, *, fill_id: str, intent_id: str, token_id: str, quantity: str = "2", price: str = "0.4", fee: str = "0"):
    return Fill(
        fill_id=fill_id, intent_id=intent_id, market_id="market-1", token_id=token_id,
        quantity=quantity, price=price, fee=fee, filled_at=now,
    )


def pair_intent(now: datetime, *, intent_id: str, token_id: str, outcome: str, pair_id: str = "pair-1", opportunity_id: str = "opp-1"):
    return OrderIntent(
        intent_id=intent_id, market_id="market-1", token_id=token_id, outcome=outcome, side="buy",
        quantity="2", limit_price="0.5", decision_at=now, expires_at=now + timedelta(seconds=30),
        risk_constraints={"pair_id": pair_id, "opportunity_id": opportunity_id},
    )


def test_open_migrates_current_schema_and_reopens_existing_database(tmp_path, now):
    path = tmp_path / "paper.sqlite3"
    first = Database.open(path)
    assert first.schema_version == 9
    first.close()

    reopened = Database.open(path)
    assert reopened.schema_version == 9
    assert "raw_events" in reopened.table_names()
    assert "risk_decisions" in reopened.table_names()
    assert "portfolio" in reopened.table_names()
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
    ledger.open_portfolio("run-1", Decimal(50))
    ledger.record_intent("run-1", intent(now))

    assert ledger.record_fill("run-1", fill(now)) is True
    assert ledger.record_fill("run-1", fill(now)) is False

    loaded = ledger.load_run("run-1")
    assert loaded.fills == [fill(now)]
    assert loaded.positions[0].quantity == Decimal(2)
    assert loaded.positions[0].cost_basis == Decimal("0.1234567891234567895")


def test_position_cost_basis_uses_storage_decimal_policy_not_caller_context(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    ledger.open_portfolio("run-1", Decimal(50))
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
    ledger.open_portfolio("run-1", Decimal(50))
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
    ledger.open_portfolio("run-1", Decimal(50))
    ledger.record_intent("run-1", intent(now))
    ledger.record_fill("run-1", fill(now))
    backup = database.backup(tmp_path / "backup.sqlite3")
    database.checkpoint()
    database.close()

    recovered = Database.open(backup)
    assert recovered.schema_version == 9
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
    database.connection.execute("DROP TABLE portfolio")
    for column in ("exposed", "potential_loss", "mark_price", "marked_at"):
        database.connection.execute(f"ALTER TABLE positions DROP COLUMN {column}")
    database.connection.execute("DELETE FROM schema_migrations WHERE version >= 3")
    database.close()

    reopened = Database.open(path)
    # The v3 step runs (risk_decisions returns) and the chain continues to the current version.
    assert reopened.schema_version == 9
    assert "risk_decisions" in reopened.table_names()
    versions = [row[0] for row in reopened.connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9]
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
    ledger.open_portfolio("run-A", Decimal(50))
    ledger.open_portfolio("run-B", Decimal(50))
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
    assert database.schema_version == 9
    connection = database.connection
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.executescript(
        """
        DROP TABLE fills;
        DROP TABLE intents;
        DROP TABLE opportunities;
        DROP TABLE portfolio;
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
        ALTER TABLE positions DROP COLUMN exposed;
        ALTER TABLE positions DROP COLUMN potential_loss;
        ALTER TABLE positions DROP COLUMN mark_price;
        ALTER TABLE positions DROP COLUMN marked_at;
        ALTER TABLE risk_decisions DROP COLUMN blocked_by;
        DELETE FROM schema_migrations WHERE version >= 4;
        """
    )
    connection.execute("PRAGMA foreign_keys = ON")
    database.close()

    reopened = Database.open(path)
    assert reopened.schema_version == 9
    versions = [row[0] for row in reopened.connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9]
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
    ledger.open_portfolio("run-A", Decimal(50))
    ledger.open_portfolio("run-B", Decimal(50))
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


def test_fill_requires_an_open_portfolio(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    ledger.record_intent("run-1", intent(now))

    with pytest.raises(ValueError, match="no open portfolio for run run-1"):
        ledger.record_fill("run-1", fill(now))


def test_open_portfolio_is_idempotent(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))

    assert ledger.open_portfolio("run-1", Decimal(50)) is True
    assert ledger.open_portfolio("run-1", Decimal(999)) is False

    state = ledger.portfolio("run-1")
    assert state.cash == Decimal(50)
    assert state.reserved == Decimal(0)
    assert state.eur_per_quote is None
    assert state.conversion_at is None


def test_buy_fill_debits_cash_and_reserves_exposed_capital(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", intent(now))

    ledger.record_fill("run-1", fill(now))

    state = ledger.portfolio("run-1")
    position = ledger.load_run("run-1").positions[0]
    assert state.cash == Decimal(50) - Decimal("0.246913578246913579")
    assert state.reserved == Decimal("0.246913578246913579")
    assert position.exposed is True
    assert position.potential_loss == Decimal("0.246913578246913579")


def test_insufficient_cash_rolls_back_the_fill(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now, cash="0.1")
    ledger.record_intent("run-1", intent(now))

    with pytest.raises(ValueError, match="insufficient paper cash"):
        ledger.record_fill("run-1", fill(now))

    assert ledger.load_run("run-1").fills == []
    assert ledger.load_run("run-1").positions == []
    assert ledger.portfolio("run-1").cash == Decimal("0.1")


def test_sell_fill_credits_cash_and_realizes_pnl(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", intent(now))
    ledger.record_intent("run-1", sell_intent(now))
    ledger.record_fill("run-1", buy_fill(now, fill_id="buy", intent_id="intent-1", token_id="yes-token"))

    ledger.record_fill("run-1", Fill(
        fill_id="sell", intent_id="sell-intent", market_id="market-1", token_id="yes-token",
        quantity="2", price="0.5", fee="0", filled_at=now + timedelta(seconds=1),
    ))

    position = ledger.load_run("run-1").positions[0]
    assert ledger.portfolio("run-1").cash == Decimal("50.2")
    assert ledger.portfolio("run-1").reserved == Decimal(0)
    assert position.quantity == Decimal(0)
    assert position.realized_pnl == Decimal("0.2")


def test_completed_pair_clears_exposure_on_both_legs(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:yes", token_id="yes-token", outcome="Yes"))
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:no", token_id="no-token", outcome="No"))

    ledger.record_fill("run-1", buy_fill(now, fill_id="pair-1:yes:0", intent_id="pair-1:yes", token_id="yes-token"))
    first = {item.token_id: item for item in ledger.load_run("run-1").positions}
    assert first["yes-token"].exposed is True
    assert ledger.portfolio("run-1").reserved == Decimal("0.8")

    ledger.record_fill("run-1", buy_fill(now, fill_id="pair-1:no:0", intent_id="pair-1:no", token_id="no-token", price="0.5"))
    both = {item.token_id: item for item in ledger.load_run("run-1").positions}
    assert both["yes-token"].exposed is False
    assert both["no-token"].exposed is False
    assert ledger.portfolio("run-1").reserved == Decimal(0)


def test_resolve_market_pays_the_winner_and_closes_positions(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", intent(now))
    ledger.record_fill("run-1", buy_fill(now, fill_id="buy", intent_id="intent-1", token_id="yes-token"))

    payout = ledger.resolve_market("run-1", "market-1", "yes-token", now + timedelta(hours=1))

    position = ledger.load_run("run-1").positions[0]
    assert payout == Decimal(2)
    assert ledger.portfolio("run-1").cash == Decimal("51.2")
    assert ledger.portfolio("run-1").reserved == Decimal(0)
    assert position.quantity == Decimal(0)
    assert position.exposed is False
    assert position.realized_pnl == Decimal("1.2")


def test_resolution_is_idempotent(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", intent(now))
    ledger.record_fill("run-1", buy_fill(now, fill_id="buy", intent_id="intent-1", token_id="yes-token"))

    ledger.resolve_market("run-1", "market-1", "yes-token", now + timedelta(hours=1))
    settled_cash = ledger.portfolio("run-1").cash
    second = ledger.resolve_market("run-1", "market-1", "yes-token", now + timedelta(hours=2))

    assert second == Decimal(0)
    assert ledger.portfolio("run-1").cash == settled_cash


def test_mark_position_records_mark_and_unrealized_pnl(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", intent(now))
    ledger.record_fill("run-1", buy_fill(now, fill_id="buy", intent_id="intent-1", token_id="yes-token"))

    ledger.mark_position("run-1", "market-1", "yes-token", Decimal("0.6"), now + timedelta(minutes=1))

    position = ledger.load_run("run-1").positions[0]
    assert position.mark_price == Decimal("0.6")
    assert position.marked_at == now + timedelta(minutes=1)
    assert position.unrealized_pnl == Decimal("0.4")


def test_set_conversion_records_eur_metadata(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)

    ledger.set_conversion("run-1", Decimal("0.92"), now + timedelta(hours=1))

    state = ledger.portfolio("run-1")
    assert state.eur_per_quote == Decimal("0.92")
    assert state.conversion_at == now + timedelta(hours=1)


def test_v4_schema_is_migrated_to_v5_with_portfolio_and_exposure_columns(tmp_path):
    path = tmp_path / "paper.sqlite3"
    database = Database.open(path)
    assert database.schema_version == 9
    connection = database.connection
    connection.execute("DROP TABLE portfolio")
    for column in ("exposed", "potential_loss", "mark_price", "marked_at"):
        connection.execute(f"ALTER TABLE positions DROP COLUMN {column}")
    connection.execute("ALTER TABLE risk_decisions DROP COLUMN blocked_by")
    connection.execute("DELETE FROM schema_migrations WHERE version >= 5")
    database.close()

    reopened = Database.open(path)
    assert reopened.schema_version == 9
    versions = [row[0] for row in reopened.connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert "portfolio" in reopened.table_names()
    columns = {row[1] for row in reopened.connection.execute("PRAGMA table_info(positions)")}
    assert {"exposed", "potential_loss", "mark_price", "marked_at"} <= columns
    reopened.close()


def test_v5_schema_is_migrated_to_v6_with_blocked_by_column(tmp_path):
    path = tmp_path / "paper.sqlite3"
    database = Database.open(path)
    assert database.schema_version == 9
    connection = database.connection
    connection.execute("ALTER TABLE risk_decisions DROP COLUMN blocked_by")
    connection.execute("DELETE FROM schema_migrations WHERE version >= 6")
    database.close()

    reopened = Database.open(path)
    assert reopened.schema_version == 9
    versions = [row[0] for row in reopened.connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    columns = {row[1] for row in reopened.connection.execute("PRAGMA table_info(risk_decisions)")}
    assert "blocked_by" in columns
    reopened.close()


def test_reopen_run_clears_terminal_lifecycle_fields(database, now):
    ledger = LedgerRepository(database)
    ledger.record_run(run(now))
    ledger.close_run("run-1", ended_at=now, status="stopped", stop_reason="market_feed_ended")
    started_before = database.connection.execute("SELECT started_at FROM runs WHERE run_id = 'run-1'").fetchone()["started_at"]

    ledger.reopen_run("run-1")

    row = database.connection.execute("SELECT * FROM runs WHERE run_id = 'run-1'").fetchone()
    assert row["status"] == "running"
    assert row["ended_at"] is None
    assert row["stop_reason"] is None
    assert row["started_at"] == started_before, "a resume keeps the run's original identity and start time"


def test_reopen_run_rejects_an_unknown_run(database):
    ledger = LedgerRepository(database)
    with pytest.raises(KeyError):
        ledger.reopen_run("missing-run")


def test_unequal_pair_legs_expose_only_the_naked_excess(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:yes", token_id="yes-token", outcome="Yes"))
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:no", token_id="no-token", outcome="No"))

    ledger.record_fill("run-1", buy_fill(now, fill_id="yes", intent_id="pair-1:yes", token_id="yes-token", quantity="3", price="0.4"))
    ledger.record_fill("run-1", buy_fill(now, fill_id="no", intent_id="pair-1:no", token_id="no-token", quantity="4", price="0.5"))

    positions = {item.token_id: item for item in ledger.load_run("run-1").positions}
    assert positions["yes-token"].exposed is False
    assert positions["yes-token"].potential_loss == Decimal(0)
    assert positions["no-token"].exposed is True
    assert positions["no-token"].potential_loss == Decimal("0.5")
    assert ledger.portfolio("run-1").reserved == Decimal("0.5")

    ledger.resolve_market("run-1", "market-1", "yes-token", now + timedelta(hours=1))
    resolved = {item.token_id: item for item in ledger.load_run("run-1").positions}
    assert resolved["yes-token"].realized_pnl == Decimal("1.8")
    assert resolved["no-token"].realized_pnl == Decimal("-2.0")


def test_complete_set_into_a_larger_position_exposes_the_true_excess(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", intent(now))
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:no", token_id="no-token", outcome="No"))
    ledger.record_fill("run-1", buy_fill(now, fill_id="momentum", intent_id="intent-1", token_id="yes-token", quantity="5", price="0.3"))

    ledger.record_fill("run-1", buy_fill(now, fill_id="pair-1:no:0", intent_id="pair-1:no", token_id="no-token", quantity="2", price="0.5"))

    positions = {item.token_id: item for item in ledger.load_run("run-1").positions}
    assert positions["yes-token"].exposed is True
    assert positions["yes-token"].potential_loss == Decimal("0.9")
    assert positions["no-token"].exposed is False
    assert ledger.portfolio("run-1").reserved == Decimal("0.9")


def test_smaller_second_leg_does_not_clear_the_larger_existing_exposure(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:no", token_id="no-token", outcome="No"))
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:yes", token_id="yes-token", outcome="Yes"))

    ledger.record_fill("run-1", buy_fill(now, fill_id="no", intent_id="pair-1:no", token_id="no-token", quantity="4", price="0.5"))
    ledger.record_fill("run-1", buy_fill(now, fill_id="yes", intent_id="pair-1:yes", token_id="yes-token", quantity="2", price="0.4"))

    positions = {item.token_id: item for item in ledger.load_run("run-1").positions}
    assert positions["no-token"].exposed is True
    assert positions["no-token"].potential_loss == Decimal("1.0")
    assert positions["yes-token"].exposed is False
    assert ledger.portfolio("run-1").reserved == Decimal("1.0")


def test_fully_closed_leg_does_not_phantom_hedge_a_naked_rebuy(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:no", token_id="no-token", outcome="No"))
    ledger.record_intent("run-1", pair_intent(now, intent_id="pair-1:yes", token_id="yes-token", outcome="Yes"))
    ledger.record_intent("run-1", OrderIntent(
        intent_id="pair-1:no:sell", market_id="market-1", token_id="no-token", outcome="No", side="sell",
        quantity="2", limit_price="0.5", decision_at=now, expires_at=now + timedelta(seconds=30),
    ))

    ledger.record_fill("run-1", buy_fill(now, fill_id="no", intent_id="pair-1:no", token_id="no-token", quantity="2.0", price="0.5"))
    ledger.record_fill("run-1", buy_fill(now, fill_id="no:sell", intent_id="pair-1:no:sell", token_id="no-token", quantity="2.0", price="0.5"))
    assert database.connection.execute("SELECT quantity FROM positions WHERE token_id = 'no-token'").fetchone()[0] == "0.0"
    ledger.record_fill("run-1", buy_fill(now, fill_id="yes", intent_id="pair-1:yes", token_id="yes-token", quantity="3", price="0.4"))

    positions = {item.token_id: item for item in ledger.load_run("run-1").positions}
    assert positions["yes-token"].exposed is True
    assert positions["yes-token"].potential_loss == Decimal("1.2")
    assert positions["no-token"].exposed is False
    assert ledger.portfolio("run-1").reserved == Decimal("1.2")


def test_resolution_of_the_losing_side_pays_zero_and_realizes_the_loss(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", intent(now))
    ledger.record_fill("run-1", buy_fill(now, fill_id="buy", intent_id="intent-1", token_id="yes-token"))

    payout = ledger.resolve_market("run-1", "market-1", "no-token", now + timedelta(hours=1))

    position = ledger.load_run("run-1").positions[0]
    assert payout == Decimal(0)
    assert ledger.portfolio("run-1").cash == Decimal("49.2")
    assert ledger.portfolio("run-1").reserved == Decimal(0)
    assert position.quantity == Decimal(0)
    assert position.realized_pnl == Decimal("-0.8")
    assert ledger.resolve_market("run-1", "market-1", "no-token", now + timedelta(hours=2)) == Decimal(0)


def test_resolving_an_unknown_market_fails_loudly(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)

    with pytest.raises(ValueError, match="unknown market for run run-1: market-x"):
        ledger.resolve_market("run-1", "market-x", "yes-token", now)


def test_mark_position_rejects_prices_outside_the_probability_range(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)
    ledger.record_intent("run-1", intent(now))
    ledger.record_fill("run-1", buy_fill(now, fill_id="buy", intent_id="intent-1", token_id="yes-token"))

    with pytest.raises(ValueError, match="mark_price must be within"):
        ledger.mark_position("run-1", "market-1", "yes-token", Decimal("1.5"), now)


def test_set_conversion_rejects_a_negative_rate(database, now):
    ledger = LedgerRepository(database)
    funded(ledger, now)

    with pytest.raises(ValueError, match="eur_per_quote must be non-negative"):
        ledger.set_conversion("run-1", Decimal("-0.5"), now)
