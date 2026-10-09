"""Integration tests for the record orchestration service.

All feeds use injected local fixture transports; no live network is touched.
"""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import SecretStr

from prediction_engine.config import (
    AppConfig,
    FeedSettings,
    ReferenceFeedSettings,
    RiskLimits,
)
from prediction_engine.domain import (
    OrderIntent,
)
from prediction_engine.service import RecordService, configure_logging
from prediction_engine.storage import Database
from prediction_engine.strategies import MOMENTUM_STRATEGY_NAME

MARKET = {
    "id": "btc-5m-1",
    "question": "Bitcoin Up or Down - 5 minutes",
    "slug": "bitcoin-up-or-down-5m",
    "outcomes": "[\"Up\", \"Down\"]",
    "clobTokenIds": "[\"yes-token\", \"no-token\"]",
    "description": "Resolves from the listed source.",
    "resolutionSource": "https://example.test/oracle",
    "tickSize": "0.01",
    "minimumOrderSize": "1",
    "feeRateBps": "20",
}


def provider_ms(offset_seconds: float = 0.0) -> int:
    return int((datetime.now(UTC) + timedelta(seconds=offset_seconds)).timestamp() * 1000)


def book_message(asset_id: str, *, bid=("0.38", "10"), ask=("0.40", "10"), offset_seconds: float = -0.05) -> str:
    return json.dumps({
        "event_type": "book",
        "asset_id": asset_id,
        "bids": [{"price": bid[0], "size": bid[1]}],
        "asks": [{"price": ask[0], "size": ask[1]}],
        "timestamp": provider_ms(offset_seconds),
    })


def delta_message(asset_id: str, *, price="0.39", size="10", offset_seconds: float = -0.01) -> str:
    return json.dumps({
        "event_type": "price_change",
        "price_changes": [{"asset_id": asset_id, "side": "BUY", "price": price, "size": size}],
        "timestamp": provider_ms(offset_seconds),
    })


def reference_frame(kind: str = "prices.crypto", offset_seconds: float = -0.01, value="104250.25") -> str:
    return json.dumps({
        "topic": kind,
        "type": "update",
        "payload": {"symbol": "btcusd", "value": value, "timestamp": provider_ms(offset_seconds)},
    })


class FixtureHttp:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    async def get_json(self, path, params):
        self.calls.append((path, params))
        return self.pages.pop(0)


class ScriptedConnection:
    def __init__(self, messages, error=None, linger=0.0):
        self.messages = list(messages)
        self.error = error
        self.linger = linger
        self.sent = []

    async def send(self, message):
        self.sent.append(message)

    async def recv(self):
        if self.messages:
            return self.messages.pop(0)
        if self.linger:
            await asyncio.sleep(self.linger)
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


class RaisingStrategy:
    name = "fixture-raising"
    version = "1"

    @property
    def config_identity(self):
        return "fixture-raising-v1"

    def on_event(self, event, context):
        raise RuntimeError("strategy boom")


class AlwaysEmitStrategy:
    """Emits one buy intent per book event, ignoring book usability."""

    def __init__(self, *, fixed_intent_id=None, net_edge="0.05", token_index=0):
        self.name = "fixture-always"
        self.version = "1"
        self.fixed_intent_id = fixed_intent_id
        self.net_edge = net_edge
        self.token_index = token_index
        self.emitted = 0

    @property
    def config_identity(self):
        return "fixture-always-v1"

    def on_event(self, event, context):
        if event.event_type not in {"book_snapshot", "book_delta"}:
            return []
        market = context.market
        token_id = market.token_ids[self.token_index]
        intent_id = self.fixed_intent_id or f"always-{self.emitted}-{token_id}"
        self.emitted += 1
        return [OrderIntent(
            intent_id=intent_id,
            market_id=market.market_id,
            token_id=token_id,
            outcome=market.outcomes[self.token_index],
            side="buy",
            quantity=Decimal(1),
            limit_price=Decimal("0.50"),
            decision_at=context.now,
            expires_at=context.now + timedelta(seconds=30),
            risk_constraints={"net_edge": self.net_edge, "strategy": self.name, "strategy_version": self.version},
        )]


class EmitBothLegsStrategy(AlwaysEmitStrategy):
    """Emits one intent per market token so a resync gap can be observed."""

    def __init__(self, **overrides):
        super().__init__(**overrides)
        self.name = "fixture-both"

    def on_event(self, event, context):
        if event.event_type not in {"book_snapshot", "book_delta"}:
            return []
        intents = []
        for index, (token_id, outcome) in enumerate(zip(context.market.token_ids, context.market.outcomes, strict=True)):
            intents.append(OrderIntent(
                intent_id=f"both-{self.emitted}-{token_id}",
                market_id=context.market.market_id,
                token_id=token_id,
                outcome=outcome,
                side="buy",
                quantity=Decimal(1),
                limit_price=Decimal("0.50"),
                decision_at=context.now,
                expires_at=context.now + timedelta(seconds=30),
                risk_constraints={"net_edge": self.net_edge, "strategy": self.name, "strategy_version": self.version},
            ))
            self.emitted += 1
        return intents


def make_config(tmp_path):
    return AppConfig(
        assets=["BTC"],
        data_dir=tmp_path,
        feed=FeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        reference_feed=ReferenceFeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        latency_ms=500,
        max_book_age_seconds=5,
    )


def build_service(tmp_path, *, connections, strategies=None, config=None, http_pages=None, reference_connections=None, **overrides):
    config = config or make_config(tmp_path)
    service = RecordService(
        config,
        database_path=tmp_path / "paper.db",
        market_ws_transport=ScriptedWebSocket(connections),
        discovery_transport=FixtureHttp(http_pages or [{"markets": [MARKET], "next_cursor": None}]),
        reference_ws_transport=ScriptedWebSocket(reference_connections) if reference_connections is not None else None,
        strategies=strategies,
        heartbeat_seconds=overrides.pop("heartbeat_seconds", 3600.0),
        **overrides,
    )
    return service


async def run_service(service, *, stop_event=None, resume_run_id=None):
    return await service.run(resume_run_id=resume_run_id, stop_event=stop_event)


def open_db(tmp_path):
    return Database.open(tmp_path / "paper.db")


def rows(db, sql, params=()):
    return db.connection.execute(sql, params).fetchall()


def crossing_messages():
    """Snapshots with asks summing below 1 so the complete-set detector fires."""
    return [
        book_message("yes-token", bid=("0.38", "10"), ask=("0.40", "10")),
        book_message("no-token", bid=("0.53", "10"), ask=("0.55", "10")),
    ]


@pytest.mark.asyncio
async def test_record_runs_full_pipeline_and_persists_every_stage(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="prediction_engine")
    service = build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])

    run_id = await run_service(service)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run is not None
    assert run["status"] == "stopped"
    assert run["stop_reason"] == "market_feed_ended"
    assert run["metrics_json"]
    event_types = [row["event_type"] for row in rows(db, "SELECT event_type FROM raw_events ORDER BY event_row_id")]
    assert event_types == ["connection_state", "book_snapshot", "book_snapshot"]
    assert rows(db, "SELECT * FROM book_snapshots") != []
    markets = rows(db, "SELECT market_id FROM markets")
    assert [m["market_id"] for m in markets] == ["btc-5m-1"]
    opportunities = rows(db, "SELECT opportunity_id, market_id FROM opportunities")
    assert len(opportunities) == 1
    assert opportunities[0]["market_id"] == "btc-5m-1"
    intents = rows(db, "SELECT * FROM intents")
    assert len(intents) == 2
    decisions = rows(db, "SELECT allowed, reason_code FROM risk_decisions")
    assert len(decisions) == 2
    assert all(decision["allowed"] == 1 for decision in decisions)
    fills = rows(db, "SELECT * FROM fills")
    assert len(fills) == 2
    portfolio = db.connection.execute("SELECT * FROM portfolio WHERE run_id = ?", (run_id,)).fetchone()
    assert portfolio is not None
    assert Decimal(portfolio["cash"]) < Decimal(run["bankroll"])
    assert Decimal(portfolio["eur_per_quote"]) == Decimal(1)
    positions = rows(db, "SELECT * FROM positions WHERE run_id = ?", (run_id,))
    assert len(positions) == 2
    db.close()


@pytest.mark.asyncio
async def test_raw_event_is_persisted_even_when_strategy_raises(tmp_path):
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[RaisingStrategy()],
    )

    await run_service(service)

    db = open_db(tmp_path)
    persisted = [row["event_type"] for row in rows(db, "SELECT event_type FROM raw_events ORDER BY event_row_id")]
    assert persisted == ["connection_state", "book_snapshot", "book_snapshot"]
    assert rows(db, "SELECT * FROM intents") == []
    assert rows(db, "SELECT * FROM fills") == []
    db.close()


@pytest.mark.asyncio
async def test_reconnect_requires_fresh_snapshot_and_blocks_unsynced_token(tmp_path):
    first = ScriptedConnection(
        [
            book_message("yes-token"),
            book_message("no-token"),
            delta_message("yes-token"),
        ],
        error=ConnectionError("dropped"),
    )
    second = ScriptedConnection(
        [
            book_message("yes-token"),
        ],
    )
    service = build_service(
        tmp_path,
        connections=[first, second],
        strategies=[EmitBothLegsStrategy()],
    )

    await run_service(service)

    db = open_db(tmp_path)
    states = [json.loads(row["raw_payload_json"])["state"] for row in rows(
        db, "SELECT raw_payload_json FROM raw_events WHERE event_type = 'connection_state' ORDER BY event_row_id")]
    assert states == ["connected", "disconnected", "connected", "resync_required"]
    decisions = rows(db, "SELECT intent_id, market_id, allowed, reason_code FROM risk_decisions ORDER BY decision_id")
    unsynced = [d for d in decisions if d["reason_code"] == "feed_unsynced"]
    assert unsynced, f"expected a feed_unsynced rejection, got {[dict(d) for d in decisions]}"
    allowed = [d for d in decisions if d["allowed"] == 1]
    assert allowed, "the re-synchronized token should still be tradeable after its fresh snapshot"
    db.close()
    assert service.health().synchronized_tokens == 1


@pytest.mark.asyncio
async def test_stale_provider_data_blocks_entry_with_recorded_decision(tmp_path):
    stale_snapshot = json.dumps({
        "event_type": "book",
        "asset_id": "yes-token",
        "bids": [{"price": "0.38", "size": "10"}],
        "asks": [{"price": "0.40", "size": "10"}],
        "timestamp": provider_ms(-120),
    })
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection([stale_snapshot])],
        strategies=[AlwaysEmitStrategy()],
    )

    await run_service(service)

    db = open_db(tmp_path)
    decisions = rows(db, "SELECT allowed, reason_code FROM risk_decisions")
    assert len(decisions) == 1
    assert decisions[0]["allowed"] == 0
    assert decisions[0]["reason_code"] == "data_age_exceeded"
    assert rows(db, "SELECT * FROM fills") == []
    assert rows(db, "SELECT * FROM intents") == []
    db.close()


@pytest.mark.asyncio
async def test_rejected_decisions_are_recorded_with_reason(tmp_path):
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[AlwaysEmitStrategy(net_edge="0")],
    )

    await run_service(service)

    db = open_db(tmp_path)
    decisions = rows(db, "SELECT allowed, reason_code FROM risk_decisions")
    assert decisions, "risk decisions must be recorded even when rejected"
    assert all(decision["allowed"] == 0 for decision in decisions)
    assert all(decision["reason_code"] == "insufficient_edge" for decision in decisions)
    assert rows(db, "SELECT * FROM fills") == []
    db.close()


@pytest.mark.asyncio
async def test_strategy_outbox_is_drained_into_opportunities(tmp_path):
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
    )

    await run_service(service)

    db = open_db(tmp_path)
    opportunities = rows(db, "SELECT opportunity_json FROM opportunities")
    assert len(opportunities) == 1
    assert json.loads(opportunities[0]["opportunity_json"])["strategy"] == "complete_set"
    db.close()


@pytest.mark.asyncio
async def test_resume_skips_intent_when_fills_already_exist(tmp_path):
    first_service = build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])
    run_id = await run_service(first_service)

    db = open_db(tmp_path)
    before = rows(db, "SELECT fill_id FROM fills ORDER BY fill_id")
    intent_row = db.connection.execute("SELECT intent_id FROM intents LIMIT 1").fetchone()
    intent_id = intent_row["intent_id"]
    db.close()
    assert before

    replay_intent = AlwaysEmitStrategy(fixed_intent_id=intent_id)
    resumed = build_service(
        tmp_path,
        connections=[ScriptedConnection([book_message("yes-token")])],
        strategies=[replay_intent],
    )

    await run_service(resumed, resume_run_id=run_id)

    db = open_db(tmp_path)
    after = rows(db, "SELECT fill_id FROM fills ORDER BY fill_id")
    assert after == before, "an intent with existing fills must never be executed again"
    db.close()


@pytest.mark.asyncio
async def test_resume_recovers_positions_into_risk_exposure_and_keeps_portfolio(tmp_path):
    first_service = build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])
    run_id = await run_service(first_service)

    db = open_db(tmp_path)
    cash_before = Decimal(db.connection.execute("SELECT cash FROM portfolio WHERE run_id = ?", (run_id,)).fetchone()["cash"])
    db.close()

    tight = AppConfig(
        assets=["BTC"],
        data_dir=tmp_path,
        feed=FeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        reference_feed=ReferenceFeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        latency_ms=500,
        max_book_age_seconds=5,
        risk=RiskLimits(max_market_exposure_eur=0.5, max_aggregate_exposure_eur=40),
    )
    resumed = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[AlwaysEmitStrategy()],
        config=tight,
    )

    await run_service(resumed, resume_run_id=run_id)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run["status"] == "stopped"
    cash_after = Decimal(db.connection.execute("SELECT cash FROM portfolio WHERE run_id = ?", (run_id,)).fetchone()["cash"])
    assert cash_after == cash_before, "resume must not re-seed or reset the paper portfolio"
    decisions = rows(db, "SELECT allowed, reason_code FROM risk_decisions WHERE intent_id LIKE 'always-%'")
    assert decisions, "the resumed service must still evaluate intents"
    assert all(decision["allowed"] == 0 for decision in decisions)
    assert all(decision["reason_code"] == "per_market_limit_exceeded" for decision in decisions)
    db.close()


@pytest.mark.asyncio
async def test_graceful_stop_finalizes_run_and_closes_database(tmp_path):
    stop_event = asyncio.Event()

    class StoppingStrategy(AlwaysEmitStrategy):
        def on_event(self, event, context):
            stop_event.set()
            return super().on_event(event, context)

    connection = ScriptedConnection(crossing_messages(), linger=5.0)
    service = build_service(
        tmp_path,
        connections=[connection],
        strategies=[StoppingStrategy()],
    )

    run_id = await run_service(service, stop_event=stop_event)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run["status"] == "stopped"
    assert run["stop_reason"] == "stop_requested"
    assert run["ended_at"] is not None
    db.close()
    assert service.is_closed


@pytest.mark.asyncio
async def test_reference_unavailable_disables_only_momentum_with_diagnostic(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="prediction_engine")
    from prediction_engine.strategies import CompleteSetStrategy, MomentumStrategy

    config = make_config(tmp_path)
    momentum = MomentumStrategy(settings=config.strategy)
    complete_set = CompleteSetStrategy(settings=config.strategy)
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[complete_set, momentum],
        reference_connections=[],  # no reference connections; credentials are absent anyway
    )

    await run_service(service)

    db = open_db(tmp_path)
    fills = rows(db, "SELECT * FROM fills")
    assert fills, "complete-set must keep executing while the reference feed is unavailable"
    intent_jsons = rows(db, "SELECT intent_json FROM intents")
    assert all(json.loads(row["intent_json"])["risk_constraints"].get("strategy") == "complete_set" for row in intent_jsons)
    db.close()
    diagnostics = [record.getMessage() for record in caplog.records]
    disabled = [message for message in diagnostics if "strategy_disabled" in message]
    assert disabled, "a diagnostic must explain why momentum is off"
    assert MOMENTUM_STRATEGY_NAME in disabled[0]
    assert "reason=" in disabled[0]
    assert service.health().reference_available is False


@pytest.mark.asyncio
async def test_reference_feed_prices_are_persisted_and_feed_history_updates(tmp_path):
    connection = ScriptedConnection(['{"op":"authed","rid":"a1"}', reference_frame()])
    config = make_config(tmp_path)
    config = config.model_copy(update={
        "reference_feed": ReferenceFeedSettings(
            api_key=SecretStr("read-key-abc"),
            api_secret=SecretStr("read-secret-xyz"),
            api_passphrase=SecretStr("read-pass-123"),
            reconnect_initial_seconds=0.001,
            reconnect_max_seconds=0.001,
            timeout_seconds=1,
        ),
    })
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages(), linger=0.05)],
        config=config,
        reference_connections=[connection],
    )

    await run_service(service)

    db = open_db(tmp_path)
    prices = rows(db, "SELECT symbol, value_kind, price FROM reference_prices")
    assert prices, "reference prices must be persisted before strategy use"
    assert prices[0]["symbol"] == "BTC"
    assert prices[0]["value_kind"] == "spot"
    db.close()
    assert service.health().last_reference_event_at is not None


@pytest.mark.asyncio
async def test_logs_never_contain_reference_credentials(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="prediction_engine")
    secrets = ("read-key-abc", "read-secret-xyz", "read-pass-123")
    config = make_config(tmp_path)
    config = config.model_copy(update={
        "reference_feed": ReferenceFeedSettings(
            api_key=SecretStr(secrets[0]),
            api_secret=SecretStr(secrets[1]),
            api_passphrase=SecretStr(secrets[2]),
            reconnect_initial_seconds=0.001,
            reconnect_max_seconds=0.001,
            timeout_seconds=1,
        ),
    })
    connection = ScriptedConnection(['{"op":"authed","rid":"a1"}', reference_frame()])
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages(), linger=0.05)],
        config=config,
        reference_connections=[connection],
    )

    await run_service(service)

    auth_frames = [sent for sent in connection.sent if "auth" in str(sent)]
    assert auth_frames, "the auth frame must go out on the wire for an authenticated reference feed"
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for secret in secrets:
        assert secret not in logged, f"credential {secret!r} leaked into logs"


@pytest.mark.asyncio
async def test_heartbeat_logs_health_at_low_cadence(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="prediction_engine")
    connection = ScriptedConnection(crossing_messages(), linger=0.05)
    service = build_service(
        tmp_path,
        connections=[connection],
        heartbeat_seconds=0.01,
    )

    await run_service(service)

    messages = [record.getMessage() for record in caplog.records if "event=heartbeat" in record.getMessage()]
    assert messages, "heartbeat must be logged periodically"
    assert "run_id=" in messages[0]
    assert "market_connected=" in messages[0]
    snapshot = service.health().as_dict()
    assert snapshot["run_id"]
    assert snapshot["synchronized_tokens"] == 2
    assert snapshot["last_market_event_at"]


@pytest.mark.asyncio
async def test_resume_rejects_unknown_run(tmp_path):
    service = build_service(tmp_path, connections=[ScriptedConnection([])])

    with pytest.raises(KeyError):
        await run_service(service, resume_run_id="missing-run")


@pytest.mark.asyncio
async def test_market_resolved_event_settles_open_positions(tmp_path):
    resolved = json.dumps({
        "event_type": "market_resolved",
        "market": "btc-5m-1",
        "winning_asset_id": "yes-token",
        "timestamp": provider_ms(0.01),
    })
    service = build_service(tmp_path, connections=[ScriptedConnection([*crossing_messages(), resolved])])

    run_id = await run_service(service)

    db = open_db(tmp_path)
    positions = rows(db, "SELECT token_id, quantity FROM positions WHERE run_id = ?", (run_id,))
    quantities = {position["token_id"]: Decimal(position["quantity"]) for position in positions}
    assert quantities["yes-token"] == 0
    assert quantities["no-token"] == 0
    db.close()


@pytest.mark.asyncio
async def test_pipeline_uses_complete_set_fee_schedule_from_market(tmp_path):
    service = build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])

    await run_service(service)

    db = open_db(tmp_path)
    fills = rows(db, "SELECT fill_json FROM fills")
    schedules = [json.loads(row["fill_json"])["fee_schedule"] for row in fills]
    assert all(schedule is not None for schedule in schedules)
    assert all(schedule["metadata"]["version"] == "provider:20" for schedule in schedules)
    db.close()


def test_configure_logging_is_idempotent_and_sets_level():
    logger = logging.getLogger("prediction_engine")
    try:
        configure_logging("DEBUG")
        configure_logging("INFO")
        assert logger.level == logging.INFO
    finally:
        logger.propagate = True


@pytest.mark.asyncio
async def test_unknown_fee_market_blocks_execution(tmp_path):
    market = dict(MARKET)
    market.pop("feeRateBps")
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        http_pages=[{"markets": [market], "next_cursor": None}],
        strategies=[AlwaysEmitStrategy()],
    )

    await run_service(service)

    db = open_db(tmp_path)
    decisions = rows(db, "SELECT allowed, reason_code FROM risk_decisions")
    assert decisions and all(decision["reason_code"] == "unknown_fee" for decision in decisions)
    assert rows(db, "SELECT * FROM fills") == []
    db.close()
