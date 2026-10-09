"""Integration tests for the record orchestration service.

All feeds use injected local fixture transports; no live network is touched.
"""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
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


def book_message(asset_id: str, *, bid=("0.38", "10"), ask=("0.40", "10"), offset_seconds: float = -0.05, event_id=None) -> str:
    payload = {
        "event_type": "book",
        "asset_id": asset_id,
        "bids": [{"price": bid[0], "size": bid[1]}],
        "asks": [{"price": ask[0], "size": ask[1]}],
        "timestamp": provider_ms(offset_seconds),
    }
    if event_id is not None:
        payload["hash"] = event_id
    return json.dumps(payload)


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


class AclosingTransport:
    """Wraps a websocket transport and counts ``aclose`` teardown calls."""

    def __init__(self, inner):
        self._inner = inner
        self.closed = 0

    async def connect(self, url):
        return await self._inner.connect(url)

    async def aclose(self):
        self.closed += 1


class RaisingStrategy:
    name = "fixture-raising"
    version = "1"

    @property
    def config_identity(self):
        return "fixture-raising-v1"

    def on_event(self, event, context):
        raise RuntimeError("strategy boom")


class AlwaysEmitStrategy:
    """Emits one buy intent per routed event, ignoring book usability."""

    def __init__(self, *, fixed_intent_id=None, net_edge="0.05", token_index=0, event_types=frozenset({"book_snapshot", "book_delta"})):
        self.name = "fixture-always"
        self.version = "1"
        self.fixed_intent_id = fixed_intent_id
        self.net_edge = net_edge
        self.token_index = token_index
        self.event_types = frozenset(event_types)
        self.emitted = 0

    @property
    def config_identity(self):
        return "fixture-always-v1"

    def on_event(self, event, context):
        if event.event_type not in self.event_types:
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


class ScriptedIntentsStrategy:
    """Emits a fixed per-routed-event batch of intents for orchestration tests."""

    name = "fixture-scripted"
    version = "1"

    def __init__(self, events):
        self.events = list(events)
        self.calls = 0

    @property
    def config_identity(self):
        return "fixture-scripted-v1"

    def on_event(self, event, context):
        if event.event_type not in {"book_snapshot", "book_delta"}:
            return []
        index = self.calls
        self.calls += 1
        if index >= len(self.events):
            return []
        intents = []
        for spec in self.events[index]:
            token_id = spec["token_id"]
            outcome = context.market.outcomes[context.market.token_ids.index(token_id)]
            opportunity_id = spec["opportunity_id"]
            intents.append(OrderIntent(
                intent_id=spec["intent_id"],
                market_id=context.market.market_id,
                token_id=token_id,
                outcome=outcome,
                side=spec.get("side", "buy"),
                quantity=Decimal(str(spec.get("quantity", 1))),
                limit_price=Decimal(str(spec["limit_price"])),
                decision_at=context.now,
                expires_at=context.now + timedelta(seconds=spec.get("ttl", 30)),
                risk_constraints={
                    "net_edge": str(spec.get("net_edge", "0.05")),
                    "opportunity_id": opportunity_id,
                    "pair_id": spec.get("pair_id", opportunity_id),
                    "strategy": self.name,
                    "strategy_version": self.version,
                },
            ))
        return intents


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
        # Zero latency: these tests run on the real clock, where a deferred intent would never see a
        # later event; latency-faithful execution is covered in test_realism.py with controlled times.
        latency_ms=0,
        max_book_age_seconds=5,
    )


def build_service(
    tmp_path, *, connections=None, strategies=None, config=None, http_pages=None,
    reference_connections=None, discovery_transport=None, market_transport=None, **overrides,
):
    config = config or make_config(tmp_path)
    service = RecordService(
        config,
        database_path=tmp_path / "paper.db",
        market_ws_transport=market_transport if market_transport is not None else ScriptedWebSocket(connections or []),
        discovery_transport=discovery_transport if discovery_transport is not None else FixtureHttp(
            http_pages or [{"markets": [MARKET], "next_cursor": None}]
        ),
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
    assert service.health().market_connected is False
    assert service.health().synchronized_tokens == 0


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
    skipped = db.connection.execute(
        "SELECT allowed, blocked_by, reason_code FROM risk_decisions WHERE intent_id = ? ORDER BY decision_id DESC LIMIT 1",
        (intent_id,),
    ).fetchone()
    assert skipped["allowed"] == 1
    assert skipped["blocked_by"] == "existing_fills", "the resume skip must be persisted as a gated decision"
    assert skipped["reason_code"] is None
    db.close()


@pytest.mark.asyncio
async def test_resume_recovers_positions_into_risk_exposure_and_keeps_portfolio(tmp_path):
    first_service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[AlwaysEmitStrategy()],
    )
    run_id = await run_service(first_service)

    db = open_db(tmp_path)
    cash_before = Decimal(db.connection.execute("SELECT cash FROM portfolio WHERE run_id = ?", (run_id,)).fetchone()["cash"])
    naked = db.connection.execute(
        "SELECT quantity, exposed FROM positions WHERE run_id = ? AND token_id = 'yes-token'", (run_id,)
    ).fetchone()
    assert Decimal(naked["quantity"]) == 2
    assert naked["exposed"] == 1
    db.close()

    tight = AppConfig(
        assets=["BTC"],
        data_dir=tmp_path,
        feed=FeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        reference_feed=ReferenceFeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        latency_ms=0,
        max_book_age_seconds=5,
        risk=RiskLimits(max_market_exposure_eur=0.5, max_aggregate_exposure_eur=40),
    )
    resumed = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[ScriptedIntentsStrategy([
            [{"intent_id": "resume-0", "token_id": "yes-token", "opportunity_id": "r0", "pair_id": None, "limit_price": "0.50"}],
            [{"intent_id": "resume-1", "token_id": "yes-token", "opportunity_id": "r1", "pair_id": None, "limit_price": "0.50"}],
        ])],
        config=tight,
    )

    await run_service(resumed, resume_run_id=run_id)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run["status"] == "stopped"
    cash_after = Decimal(db.connection.execute("SELECT cash FROM portfolio WHERE run_id = ?", (run_id,)).fetchone()["cash"])
    assert cash_after == cash_before, "resume must not re-seed or reset the paper portfolio"
    decisions = rows(db, "SELECT allowed, reason_code FROM risk_decisions WHERE intent_id LIKE 'resume-%'")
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
    assert snapshot["market_connected"] is False, "a normal feed end is reported as disconnected"
    assert snapshot["synchronized_tokens"] == 0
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


def risk_config(tmp_path, **limits):
    return AppConfig(
        assets=["BTC"],
        data_dir=tmp_path,
        feed=FeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        reference_feed=ReferenceFeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        latency_ms=0,
        max_book_age_seconds=5,
        risk=RiskLimits(**limits),
    )


@pytest.mark.asyncio
async def test_later_intent_in_same_event_sees_earlier_intent_exposure(tmp_path):
    strategy = ScriptedIntentsStrategy([[
        {"intent_id": "first", "token_id": "yes-token", "opportunity_id": "o1", "pair_id": None, "quantity": "0.1", "limit_price": "0.40"},
        {"intent_id": "second", "token_id": "yes-token", "opportunity_id": "o2", "pair_id": None, "quantity": "0.1", "limit_price": "0.40"},
    ]])
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection([book_message("yes-token")])],
        strategies=[strategy],
        config=risk_config(tmp_path, max_market_exposure_eur=0.05, max_aggregate_exposure_eur=0.05),
    )

    await run_service(service)

    db = open_db(tmp_path)
    decisions = {decision["intent_id"]: decision for decision in rows(
        db, "SELECT intent_id, allowed, reason_code FROM risk_decisions")}
    assert decisions["first"]["allowed"] == 1
    assert decisions["second"]["allowed"] == 0
    assert decisions["second"]["reason_code"] == "per_market_limit_exceeded", (
        "a later evaluation must see the exposure committed by the earlier intent in the same event"
    )
    db.close()


@pytest.mark.asyncio
async def test_competing_pair_for_same_market_is_blocked(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="prediction_engine")
    strategy = ScriptedIntentsStrategy([
        [{"intent_id": "pair-a:yes-token", "token_id": "yes-token", "opportunity_id": "pair-a", "limit_price": "0.40"}],
        [{"intent_id": "pair-b:no-token", "token_id": "no-token", "opportunity_id": "pair-b", "limit_price": "0.55"}],
    ])
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[strategy],
    )

    await run_service(service)

    db = open_db(tmp_path)
    intent_ids = [row["intent_id"] for row in rows(db, "SELECT intent_id FROM intents")]
    assert intent_ids == ["pair-a:yes-token"], "the competing pair must not reach the ledger"
    assert rows(db, "SELECT * FROM fills WHERE intent_id = 'pair-b:no-token'") == []
    db.close()
    messages = [record.getMessage() for record in caplog.records]
    blocked = [message for message in messages if "pair_in_flight_blocked" in message]
    assert blocked, "the competing pair must be refused with a diagnostic"
    assert "pair-b" in blocked[0]


@pytest.mark.asyncio
async def test_distinct_pair_is_allowed_after_previous_pair_completes(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="prediction_engine")
    strategy = ScriptedIntentsStrategy([
        [{"intent_id": "pair-a:yes-token", "token_id": "yes-token", "opportunity_id": "pair-a", "limit_price": "0.40"}],
        [{"intent_id": "pair-a:no-token", "token_id": "no-token", "opportunity_id": "pair-a", "limit_price": "0.55"}],
        [{"intent_id": "pair-c:yes-token", "token_id": "yes-token", "opportunity_id": "pair-c", "limit_price": "0.40"}],
    ])
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection([*crossing_messages(), book_message("yes-token")])],
        strategies=[strategy],
    )

    await run_service(service)

    db = open_db(tmp_path)
    intent_ids = sorted(row["intent_id"] for row in rows(db, "SELECT intent_id FROM intents"))
    assert intent_ids == ["pair-a:no-token", "pair-a:yes-token", "pair-c:yes-token"]
    db.close()
    messages = [record.getMessage() for record in caplog.records]
    assert not [message for message in messages if "pair_in_flight_blocked" in message]


@pytest.mark.asyncio
async def test_resume_blocks_until_fresh_snapshot_then_allows(tmp_path):
    first_service = build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])
    run_id = await run_service(first_service)

    resumed = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[ScriptedIntentsStrategy([
            [{"intent_id": "resume-0", "token_id": "no-token", "opportunity_id": "r0", "pair_id": None, "limit_price": "0.55"}],
            [{"intent_id": "resume-1", "token_id": "no-token", "opportunity_id": "r1", "pair_id": None, "limit_price": "0.55"}],
        ])],
    )

    await run_service(resumed, resume_run_id=run_id)

    db = open_db(tmp_path)
    decisions = rows(db, "SELECT intent_id, allowed, reason_code FROM risk_decisions WHERE intent_id LIKE 'resume-%' ORDER BY decision_id")
    assert [decision["reason_code"] for decision in decisions] == ["feed_unsynced", None]
    assert [decision["allowed"] for decision in decisions] == [0, 1]
    recorded = [row["intent_id"] for row in rows(db, "SELECT intent_id FROM intents WHERE intent_id LIKE 'resume-%'")]
    assert recorded == ["resume-1"], "no intent may be recorded before a fresh snapshot arrives"
    db.close()


@pytest.mark.asyncio
async def test_hedged_pair_consumes_zero_exposure_for_risk_limits(tmp_path):
    strategy = ScriptedIntentsStrategy([
        [{"intent_id": "hedge-yes", "token_id": "yes-token", "opportunity_id": "h-yes", "pair_id": None, "quantity": "0.1", "limit_price": "0.40"}],
        [{"intent_id": "hedge-no", "token_id": "no-token", "opportunity_id": "h-no", "pair_id": None, "quantity": "0.1", "limit_price": "0.55"}],
        [{"intent_id": "after-hedge", "token_id": "yes-token", "opportunity_id": "h-after", "pair_id": None, "quantity": "0.2", "limit_price": "0.40"}],
    ])
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection([*crossing_messages(), book_message("yes-token")])],
        strategies=[strategy],
        config=risk_config(tmp_path, max_market_exposure_eur=0.10, max_aggregate_exposure_eur=0.10),
    )

    await run_service(service)

    db = open_db(tmp_path)
    decisions = {decision["intent_id"]: decision for decision in rows(
        db, "SELECT intent_id, allowed, reason_code FROM risk_decisions")}
    assert decisions["hedge-yes"]["allowed"] == 1
    assert decisions["hedge-no"]["allowed"] == 1
    assert decisions["after-hedge"]["allowed"] == 1, (
        "a fully hedged pair leaves no naked exposure, so the per-market limit must not block a new intent "
        "(gross per-leg notional would already exceed the limit and reject it here)"
    )
    db.close()


@pytest.mark.asyncio
async def test_resume_reanchors_daily_loss_and_drawdown_after_restart(tmp_path):
    first = ScriptedIntentsStrategy([
        [{"intent_id": "loss:buy", "token_id": "yes-token", "opportunity_id": "loss-b", "pair_id": None, "quantity": "1", "limit_price": "0.40"}],
        [{"intent_id": "loss:sell", "token_id": "yes-token", "opportunity_id": "loss-s", "pair_id": None, "side": "sell", "quantity": "1", "limit_price": "0.30"}],
    ])
    first_service = build_service(
        tmp_path, connections=[ScriptedConnection(crossing_messages())], strategies=[first],
    )
    run_id = await run_service(first_service)

    db = open_db(tmp_path)
    realized = Decimal(db.connection.execute(
        "SELECT realized_pnl FROM positions WHERE run_id = ? AND token_id = 'yes-token'", (run_id,)).fetchone()["realized_pnl"])
    assert realized < 0, "the first run must realize an intraday loss to exercise the restart re-anchor"
    db.close()

    resumed = build_service(
        tmp_path,
        connections=[ScriptedConnection([book_message("yes-token")])],
        strategies=[ScriptedIntentsStrategy(
            [[{"intent_id": "after-restart", "token_id": "yes-token", "opportunity_id": "r", "pair_id": None, "quantity": "1", "limit_price": "0.40"}]])],
        config=risk_config(tmp_path, max_daily_loss_eur=0.001, max_drawdown_eur=0.001),
    )

    await run_service(resumed, resume_run_id=run_id)

    db = open_db(tmp_path)
    decision = db.connection.execute(
        "SELECT allowed, reason_code FROM risk_decisions WHERE intent_id = 'after-restart'").fetchone()
    assert decision is not None
    assert decision["allowed"] == 1 and decision["reason_code"] is None, (
        "on restart the daily-loss/drawdown anchors re-anchor to current equity; the intraday trip is NOT recovered "
        "(documented limitation, see HANDOFF)"
    )
    db.close()


@pytest.mark.asyncio
async def test_duplicate_raw_event_is_not_routed_twice(tmp_path):
    duplicate = book_message("yes-token", event_id="provider-hash-1")
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection([duplicate, duplicate])],
        strategies=[AlwaysEmitStrategy()],
    )

    await run_service(service)

    db = open_db(tmp_path)
    raw = rows(db, "SELECT event_type FROM raw_events WHERE event_type = 'book_snapshot'")
    assert len(raw) == 1, "a retried provider event must be stored once"
    snapshots = rows(db, "SELECT * FROM book_snapshots")
    assert len(snapshots) == 1, "a deduplicated event must not be re-routed through book state"
    db.close()


@pytest.mark.asyncio
async def test_health_reports_disconnected_after_feed_ends(tmp_path):
    service = build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())])

    await run_service(service)

    assert service.health().market_connected is False
    assert service.health().synchronized_tokens == 0


@pytest.mark.asyncio
async def test_cancelling_run_reaps_child_tasks_without_closed_db_writes(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="prediction_engine")
    connection = ScriptedConnection([], linger=5.0)
    service = build_service(tmp_path, connections=[connection])

    task = asyncio.create_task(service.run())
    for _ in range(200):
        await asyncio.sleep(0.005)
        if any(candidate.get_name() == "market-feed" for candidate in asyncio.all_tasks()):
            break

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Let any cancelled child finish unwinding before inspecting the task set.
    for _ in range(5):
        await asyncio.sleep(0)

    leaked = {
        candidate.get_name()
        for candidate in asyncio.all_tasks()
        if candidate is not asyncio.current_task() and not candidate.done()
    }
    assert "market-feed" not in leaked, f"supervisor cancellation leaked feed tasks: {leaked}"
    assert "heartbeat" not in leaked, f"supervisor cancellation leaked the heartbeat task: {leaked}"
    assert service.is_closed
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "Cannot operate on a closed database" not in logged


def bankroll_config(tmp_path, bankroll, **limits):
    return AppConfig(
        assets=["BTC"],
        data_dir=tmp_path,
        feed=FeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        reference_feed=ReferenceFeedSettings(reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1),
        latency_ms=0,
        max_book_age_seconds=5,
        paper_bankrolls_eur=[bankroll],
        risk=RiskLimits(**limits),
    )


@pytest.mark.asyncio
async def test_cash_exhaustion_does_not_kill_the_run(tmp_path):
    events = [
        [{"intent_id": f"buy-{index}", "token_id": "yes-token", "opportunity_id": f"o{index}", "pair_id": None,
          "quantity": "1", "limit_price": "0.50"}]
        for index in range(6)
    ]
    messages = [book_message("yes-token", event_id=f"ev{index}") for index in range(6)]
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(messages)],
        strategies=[ScriptedIntentsStrategy(events)],
        config=bankroll_config(tmp_path, 1.0),
    )

    run_id = await run_service(service)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run["status"] == "stopped", "running out of paper cash must never fail the run"
    assert run["stop_reason"] == "market_feed_ended"
    decisions = rows(db, "SELECT reason_code FROM risk_decisions")
    assert any(decision["reason_code"] == "insufficient_cash" for decision in decisions), (
        "the cash bound must surface as a persisted rejection, not a crash"
    )
    db.close()


@pytest.mark.asyncio
async def test_ledger_cash_shortfall_is_rejected_not_fatal(tmp_path, caplog):
    caplog.set_level(logging.ERROR, logger="prediction_engine")
    strategy = ScriptedIntentsStrategy([[
        {"intent_id": "edge-buy", "token_id": "yes-token", "opportunity_id": "edge", "pair_id": None,
         "quantity": "1", "limit_price": "0.50"},
    ]])
    # limit == cash == 0.50 so the risk cash gate passes exactly; the taker fee
    # makes the ledger cost 0.505 and only the service-level catch can save it.
    message = book_message("yes-token", bid=("0.48", "10"), ask=("0.50", "10"), event_id="edge-ev")
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection([message])],
        strategies=[strategy],
        config=bankroll_config(tmp_path, 0.5),
    )

    run_id = await run_service(service)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run["status"] == "stopped"
    rejected = [decision for decision in rows(db, "SELECT allowed, reason_code FROM risk_decisions")
                if decision["reason_code"] == "insufficient_cash"]
    assert rejected, "the ledger's cash shortfall must be persisted as a rejection"
    assert rejected[0]["allowed"] == 0
    assert rows(db, "SELECT * FROM fills") == []
    db.close()
    assert any("execution_rejected_insufficient_cash" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_reference_feed_escape_marks_unavailable_with_reason(tmp_path, caplog):
    caplog.set_level(logging.ERROR, logger="prediction_engine")
    config = make_config(tmp_path)
    config = config.model_copy(update={
        "reference_feed": ReferenceFeedSettings(
            api_key=SecretStr("read-key-abc"), api_secret=SecretStr("read-secret-xyz"),
            api_passphrase=SecretStr("read-pass-123"),
            reconnect_initial_seconds=0.001, reconnect_max_seconds=0.001, timeout_seconds=1,
        ),
    })
    # A RuntimeError is outside the reference feed's reconnect vocabulary, so it
    # escapes ``subscribe``; availability must still drop with the reason.
    connection = ScriptedConnection([], error=RuntimeError("protocol blew up"))
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages(), linger=0.1)],
        config=config,
        reference_connections=[connection],
    )

    await run_service(service)

    assert service.health().reference_available is False
    assert "protocol blew up" in (service.health().reference_reason or "")
    assert any("reference_feed_failed" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_unrealized_naked_loss_marks_equity_and_trips_daily_loss(tmp_path):
    strategy = ScriptedIntentsStrategy([
        [{"intent_id": "long", "token_id": "yes-token", "opportunity_id": "o1", "pair_id": None,
          "quantity": "1", "limit_price": "0.40"}],
        [{"intent_id": "after-drop", "token_id": "yes-token", "opportunity_id": "o2", "pair_id": None,
          "quantity": "1", "limit_price": "0.40"}],
    ])
    messages = [
        book_message("yes-token", event_id="mark-0"),
        book_message("yes-token", bid=("0.10", "10"), ask=("0.12", "10"), event_id="mark-1"),
    ]
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(messages)],
        strategies=[strategy],
        config=risk_config(tmp_path, max_daily_loss_eur=0.1, max_drawdown_eur=10),
    )

    await run_service(service)

    db = open_db(tmp_path)
    decisions = {decision["intent_id"]: decision for decision in rows(
        db, "SELECT intent_id, allowed, reason_code FROM risk_decisions")}
    assert decisions["long"]["allowed"] == 1
    assert decisions["after-drop"]["allowed"] == 0
    assert decisions["after-drop"]["reason_code"] == "daily_loss_exceeded", (
        "an unrealized naked loss marked from the book must move equity and trip the daily-loss circuit"
    )
    db.close()


@pytest.mark.asyncio
async def test_pair_gate_skip_is_persisted_as_a_blocked_decision(tmp_path):
    strategy = ScriptedIntentsStrategy([
        [{"intent_id": "pair-a:yes-token", "token_id": "yes-token", "opportunity_id": "pair-a", "limit_price": "0.40"}],
        [{"intent_id": "pair-b:no-token", "token_id": "no-token", "opportunity_id": "pair-b", "limit_price": "0.55"}],
    ])
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        strategies=[strategy],
    )

    await run_service(service)

    db = open_db(tmp_path)
    row = db.connection.execute(
        "SELECT allowed, blocked_by, reason_code FROM risk_decisions WHERE intent_id = 'pair-b:no-token'"
    ).fetchone()
    assert row is not None, "the gated intent must still leave a decision row"
    assert row["allowed"] == 1, "the risk verdict itself was allowed"
    assert row["blocked_by"] == "pair_in_flight"
    assert row["reason_code"] is None
    db.close()


@pytest.mark.asyncio
async def test_run_closes_injected_transports_on_normal_exit(tmp_path):
    transport = AclosingTransport(ScriptedWebSocket([ScriptedConnection(crossing_messages())]))
    service = build_service(tmp_path, market_transport=transport)

    await run_service(service)

    assert transport.closed == 1, "the injected transport pool must be released on exit"


@pytest.mark.asyncio
async def test_run_closes_injected_transports_on_failure(tmp_path):
    transport = AclosingTransport(ScriptedWebSocket([RuntimeError("connect boom")]))
    service = build_service(tmp_path, market_transport=transport)

    with pytest.raises(RuntimeError):
        await run_service(service)

    assert transport.closed == 1, "a failed run must still release the injected transport pool"


@pytest.mark.asyncio
async def test_market_feed_failure_finalizes_run_failed_with_reason(tmp_path):
    service = build_service(tmp_path, connections=[RuntimeError("connect boom")])

    with pytest.raises(RuntimeError):
        await run_service(service)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT * FROM runs").fetchone()
    assert run["status"] == "failed"
    assert run["stop_reason"] == "RuntimeError"
    assert run["ended_at"] is not None
    db.close()
    assert service.is_closed


@pytest.mark.asyncio
async def test_injected_clock_sets_run_lifecycle_timestamps(tmp_path):
    fixed = datetime(2026, 10, 8, 12, 0, 0, tzinfo=UTC)
    service = build_service(
        tmp_path,
        connections=[ScriptedConnection(crossing_messages())],
        clock=lambda: fixed,
    )

    run_id = await run_service(service)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run["started_at"] == "2026-10-08T12:00:00+00:00"
    assert run["ended_at"] == "2026-10-08T12:00:00+00:00"
    db.close()


@pytest.mark.asyncio
async def test_resumed_complete_set_does_not_double_buy(tmp_path):
    messages = crossing_messages()
    first = build_service(tmp_path, connections=[ScriptedConnection(list(messages))])
    run_id = await run_service(first)

    db = open_db(tmp_path)
    before = rows(db, "SELECT fill_id FROM fills ORDER BY fill_id")
    db.close()
    assert before, "the first session must record fills to make the resume guard meaningful"

    resumed = build_service(tmp_path, connections=[ScriptedConnection(list(messages))])
    await run_service(resumed, resume_run_id=run_id)

    db = open_db(tmp_path)
    after = rows(db, "SELECT fill_id FROM fills ORDER BY fill_id")
    assert after == before, "replaying the same crossing book after a resume must not buy the pair twice"
    db.close()


# ------------------------------------------------- discovery resilience / rotation

MARKET_2 = {
    **MARKET, "id": "btc-5m-2", "clobTokenIds": "[\"yes-2\", \"no-2\"]",
}


class ScriptedHttp:
    """Each call consumes one step (an Exception is raised); the last step repeats."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.calls = 0

    async def get_json(self, path, params):
        self.calls += 1
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, Exception):
            raise step
        return step


class LiveConnection:
    """A connection fed from a queue so tests can inject messages mid-run."""

    def __init__(self):
        self.queue = asyncio.Queue()
        self.sent = []

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def recv(self):
        return await self.queue.get()

    async def close(self):
        pass


def page(*markets):
    return {"markets": list(markets), "next_cursor": None}


def rotation_config(tmp_path, interval=0.01):
    return AppConfig(
        assets=["BTC"], data_dir=tmp_path,
        feed=FeedSettings(
            reconnect_initial_seconds=0.001, reconnect_max_seconds=0.004, timeout_seconds=1,
            discovery_interval_seconds=interval,
        ),
        latency_ms=0, max_book_age_seconds=5,
    )


async def until(predicate, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.002)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("boom"),
        httpx.ReadTimeout("slow"),
        httpx.HTTPStatusError("503", request=httpx.Request("GET", "http://x"), response=httpx.Response(503)),
        httpx.HTTPStatusError("429", request=httpx.Request("GET", "http://x"), response=httpx.Response(429)),
        ValueError("malformed json"),
    ],
    ids=["connect", "timeout", "http-503", "http-429", "malformed"],
)
async def test_discovery_failure_retries_with_backoff_and_run_survives(tmp_path, caplog, failure):
    caplog.set_level(logging.INFO, logger="prediction_engine")
    http = ScriptedHttp([failure, failure, page(MARKET)])
    service = build_service(
        tmp_path, discovery_transport=http, connections=[ScriptedConnection(crossing_messages())],
        config=rotation_config(tmp_path, interval=3600),
    )

    run_id = await run_service(service)

    db = open_db(tmp_path)
    run = db.connection.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run["status"] == "stopped"
    assert http.calls == 3
    failures = [r.getMessage() for r in caplog.records if "event=discovery_failed" in r.getMessage()]
    assert len(failures) == 2
    assert "attempt=1" in failures[0] and "attempt=2" in failures[1]
    assert f"error={type(failure).__name__}" in failures[0]
    assert "retry_in=0.001" in failures[0] and "retry_in=0.002" in failures[1]
    assert [m["market_id"] for m in rows(db, "SELECT market_id FROM markets")] == ["btc-5m-1"]


@pytest.mark.asyncio
async def test_discovery_backoff_is_capped_at_reconnect_max(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="prediction_engine")
    http = ScriptedHttp([httpx.ConnectError("x")] * 5 + [page(MARKET)])
    service = build_service(
        tmp_path, discovery_transport=http, connections=[ScriptedConnection([])],
        config=rotation_config(tmp_path, interval=3600),
    )

    await run_service(service)

    delays = [r.getMessage().split("retry_in=")[1].split()[0] for r in caplog.records if "event=discovery_failed" in r.getMessage()]
    assert delays == ["0.001", "0.002", "0.004", "0.004", "0.004"]


@pytest.mark.asyncio
async def test_stop_request_ends_a_discovery_that_never_succeeds(tmp_path):
    http = ScriptedHttp([httpx.ConnectError("down")])
    service = build_service(tmp_path, discovery_transport=http, config=rotation_config(tmp_path))
    stop = asyncio.Event()
    task = asyncio.create_task(run_service(service, stop_event=stop))
    await until(lambda: http.calls >= 3)

    stop.set()
    run_id = await asyncio.wait_for(task, 2)

    assert service.is_closed
    db = open_db(tmp_path)
    run = db.connection.execute("SELECT status, stop_reason FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert (run["status"], run["stop_reason"]) == ("stopped", "stop_requested")
    calls = http.calls
    await asyncio.sleep(0.02)
    assert http.calls == calls  # no leaked retry task


@pytest.mark.asyncio
async def test_cancellation_during_discovery_backoff_is_clean(tmp_path):
    http = ScriptedHttp([httpx.ConnectError("down")])
    service = build_service(tmp_path, discovery_transport=http, config=rotation_config(tmp_path))
    task = asyncio.create_task(run_service(service))
    await until(lambda: http.calls >= 2)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert service.is_closed
    calls = http.calls
    await asyncio.sleep(0.02)
    assert http.calls == calls
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and t.get_name() in {"market-feed", "rediscovery"}] == []
    db = open_db(tmp_path)
    assert db.connection.execute("SELECT status FROM runs").fetchone()["status"] == "stopped"


@pytest.mark.asyncio
async def test_zero_markets_logs_warning_and_keeps_polling_until_found(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="prediction_engine")
    http = ScriptedHttp([page(), page(), page(MARKET)])
    service = build_service(
        tmp_path, discovery_transport=http, connections=[ScriptedConnection(crossing_messages())],
        config=rotation_config(tmp_path),
    )

    await run_service(service)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "event=discovery_empty" in r.getMessage()]
    assert len(warnings) == 2
    assert http.calls == 3
    assert [m["market_id"] for m in rows(open_db(tmp_path), "SELECT market_id FROM markets")] == ["btc-5m-1"]


@pytest.mark.asyncio
async def test_rediscovery_adds_new_market_subscribes_tokens_and_persists_it(tmp_path):
    http = ScriptedHttp([page(MARKET), page(MARKET, MARKET_2)])
    connection = LiveConnection()
    service = build_service(
        tmp_path, discovery_transport=http, connections=[connection], config=rotation_config(tmp_path),
    )
    stop = asyncio.Event()
    task = asyncio.create_task(run_service(service, stop_event=stop))
    await until(lambda: any(m.get("operation") == "subscribe" for m in connection.sent))

    assert connection.sent[0]["type"] == "market"
    assert connection.sent[0]["assets_ids"] == ["yes-token", "no-token"]
    subscribe = next(m for m in connection.sent if m.get("operation") == "subscribe")
    assert subscribe["assets_ids"] == ["yes-2", "no-2"]
    await connection.queue.put(book_message("yes-2"))
    db = open_db(tmp_path)
    await until(lambda: rows(db, "SELECT 1 FROM book_snapshots WHERE market_id = 'btc-5m-2'"))
    stop.set()
    await asyncio.wait_for(task, 2)

    stored = {m["market_id"]: m["status"] for m in rows(open_db(tmp_path), "SELECT market_id, status FROM markets")}
    assert stored == {"btc-5m-1": "open", "btc-5m-2": "open"}


@pytest.mark.asyncio
async def test_rediscovery_drops_finished_markets_and_unsubscribes(tmp_path):
    http = ScriptedHttp([page(MARKET), page(MARKET_2)])
    connection = LiveConnection()
    service = build_service(
        tmp_path, discovery_transport=http, connections=[connection], config=rotation_config(tmp_path),
    )
    stop = asyncio.Event()
    task = asyncio.create_task(run_service(service, stop_event=stop))
    await until(lambda: any(m.get("operation") == "unsubscribe" for m in connection.sent))

    unsubscribe = next(m for m in connection.sent if m.get("operation") == "unsubscribe")
    assert unsubscribe["assets_ids"] == ["yes-token", "no-token"]
    assert set(service._markets) == {"btc-5m-2"}
    assert set(service._token_market) == {"yes-2", "no-2"}
    stop.set()
    await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
async def test_markets_with_open_positions_are_kept_until_resolved(tmp_path):
    http = ScriptedHttp([page(MARKET), page(MARKET_2)])
    connection = LiveConnection()
    service = build_service(
        tmp_path, discovery_transport=http, connections=[connection], config=rotation_config(tmp_path, interval=0.01),
        strategies=[AlwaysEmitStrategy()],
    )
    stop = asyncio.Event()
    for message in crossing_messages():
        connection.queue.put_nowait(message)
    task = asyncio.create_task(run_service(service, stop_event=stop))
    db = open_db(tmp_path)
    await until(lambda: rows(db, "SELECT 1 FROM positions WHERE quantity != '0'"))
    await until(lambda: http.calls >= 3)

    assert "btc-5m-1" in service._markets
    assert not any(m.get("operation") == "unsubscribe" and "yes-token" in m["assets_ids"] for m in connection.sent)
    stop.set()
    await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
async def test_empty_rediscovery_pass_keeps_tracked_markets(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="prediction_engine")
    http = ScriptedHttp([page(MARKET), page()])
    connection = LiveConnection()
    service = build_service(
        tmp_path, discovery_transport=http, connections=[connection], config=rotation_config(tmp_path),
    )
    stop = asyncio.Event()
    task = asyncio.create_task(run_service(service, stop_event=stop))
    await until(lambda: http.calls >= 3)

    assert set(service._markets) == {"btc-5m-1"}
    assert [m for m in connection.sent if "operation" in m] == []
    assert any("event=discovery_empty" in r.getMessage() for r in caplog.records)
    stop.set()
    await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
async def test_rediscovery_survives_transient_failure_after_start(tmp_path):
    http = ScriptedHttp([page(MARKET), httpx.ConnectError("blip"), page(MARKET, MARKET_2)])
    connection = LiveConnection()
    service = build_service(
        tmp_path, discovery_transport=http, connections=[connection], config=rotation_config(tmp_path),
    )
    stop = asyncio.Event()
    task = asyncio.create_task(run_service(service, stop_event=stop))
    await until(lambda: any(m.get("operation") == "subscribe" for m in connection.sent))
    stop.set()
    run_id = await asyncio.wait_for(task, 2)

    run = open_db(tmp_path).connection.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    assert run["status"] == "stopped"


@pytest.mark.asyncio
async def test_market_resolved_with_a_condition_id_settles_via_the_winning_token(tmp_path):
    # Live market_resolved events carry the condition id in "market", not the Gamma id the service keys markets by.
    resolved = json.dumps({
        "event_type": "market_resolved", "market": "0xcondition-not-the-gamma-id",
        "winning_asset_id": "yes-token", "timestamp": provider_ms(0.01),
    })
    service = build_service(tmp_path, connections=[ScriptedConnection([*crossing_messages(), resolved])])

    run_id = await run_service(service)

    db = open_db(tmp_path)
    quantities = {row["token_id"]: Decimal(row["quantity"]) for row in rows(
        db, "SELECT token_id, quantity FROM positions WHERE run_id = ?", (run_id,))}
    assert quantities and all(quantity == 0 for quantity in quantities.values()), "positions must settle"
    db.close()


@pytest.mark.asyncio
async def test_pair_is_rejected_whole_when_cash_cannot_fund_both_legs(tmp_path):
    strategy = ScriptedIntentsStrategy([[
        {"intent_id": "p:yes-token", "token_id": "yes-token", "opportunity_id": "p", "quantity": "5", "limit_price": "0.40"},
        {"intent_id": "p:no-token", "token_id": "no-token", "opportunity_id": "p", "quantity": "5", "limit_price": "0.55"},
    ]])
    # 5 * 0.40 = 2.0 fits in 3.0 cash but both legs (2.0 + 2.75) do not.
    service = build_service(
        tmp_path, connections=[ScriptedConnection(crossing_messages())], strategies=[strategy],
        config=bankroll_config(tmp_path, 3.0, max_order_eur=10),
    )

    await run_service(service)

    db = open_db(tmp_path)
    assert rows(db, "SELECT * FROM fills") == [], "no leg of an unfundable pair may fill (no naked leg)"
    reasons = {row["intent_id"]: row["reason_code"] for row in rows(db, "SELECT intent_id, reason_code FROM risk_decisions")}
    assert reasons == {"p:yes-token": "insufficient_cash", "p:no-token": "insufficient_cash"}
    db.close()
