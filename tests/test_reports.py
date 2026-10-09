"""Report metrics against hand-calculated ledgers."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_service import (
    ScriptedConnection,
    build_service,
    crossing_messages,
    make_config,
    run_service,
)

from prediction_engine.analysis import build_report, build_sensitivity
from prediction_engine.domain import Fill, OrderIntent, StrategyRun
from prediction_engine.risk import RiskDecision, RiskReason
from prediction_engine.storage import (
    Database,
    LedgerRepository,
    OpportunityRepository,
    RiskDecisionRepository,
)

NOW = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)


@pytest.fixture
def database(tmp_path):
    db = Database.open(tmp_path / "paper.db")
    yield db
    db.close()


def open_run(database, bankroll="50"):
    ledger = LedgerRepository(database)
    ledger.record_run(StrategyRun(
        run_id="r1", strategy="paper-record", strategy_version="1", started_at=NOW,
        bankroll=Decimal(bankroll), status="running", metrics={"eur_conversion": "parity"},
    ))
    ledger.open_portfolio("r1", Decimal(bankroll), eur_per_quote=Decimal(1), conversion_at=NOW)
    return ledger


def buy(ledger, token, quantity, price, fee, *, opportunity="opp-1", at=NOW):
    intent = OrderIntent(
        intent_id=f"i-{token}", market_id="m1", token_id=token, outcome=token, side="buy",
        quantity=Decimal(quantity), limit_price=Decimal(price), decision_at=at, expires_at=at + timedelta(seconds=30),
        risk_constraints={"net_edge": "0.05", "opportunity_id": opportunity, "pair_id": opportunity},
    )
    ledger.record_intent("r1", intent)
    ledger.record_fill("r1", Fill(
        fill_id=f"f-{token}", intent_id=intent.intent_id, market_id="m1", token_id=token,
        quantity=Decimal(quantity), price=Decimal(price), fee=Decimal(fee), filled_at=at,
    ))


def test_empty_run_reports_zeros_and_caveats(database):
    open_run(database)

    report = build_report(database, "r1")

    assert report.execution["fills"] == 0
    assert report.pnl["realized_pnl"] == "0"
    assert report.pnl["marked_pnl_vs_bankroll"] == "0"
    assert report.opportunities["net_edge"]["median"] is None
    assert any("empty run" in caveat for caveat in report.caveats)
    assert any("sharpe" in caveat for caveat in report.caveats)


def test_unknown_run_raises(database):
    with pytest.raises(KeyError):
        build_report(database, "missing")


def test_resolved_pair_matches_hand_calculation(database):
    ledger = open_run(database)
    buy(ledger, "yes", "10", "0.40", "0.10")
    buy(ledger, "no", "10", "0.55", "0.10")
    ledger.resolve_market("r1", "m1", "yes", NOW + timedelta(minutes=5))

    report = build_report(database, "r1")

    # cost 4.10 + 5.60 = 9.70; payout 10; realized 0.30; cash 50 - 9.70 + 10
    assert report.execution["fees"] == "0.20"
    assert report.execution["notional"] == "9.50"
    assert report.pnl["realized_pnl"] == "0.30"
    assert report.pnl["cash"] == "50.30"
    assert report.pnl["marked_pnl_vs_bankroll"] == "0.30"
    assert report.exposure["open_positions"] == 0
    assert report.exposure["closed_positions"] == 2
    assert report.exposure["mean_holding_seconds_closed"] == "300.0"
    assert report.opportunities["executed"] == 1
    assert report.execution["partial_fill_rate"] == "0"


def test_unresolved_single_leg_is_marked_not_realized(database):
    ledger = open_run(database)
    buy(ledger, "yes", "10", "0.40", "0.10")
    ledger.mark_position("r1", "m1", "yes", Decimal("0.30"), NOW)

    report = build_report(database, "r1")

    assert report.pnl["realized_pnl"] == "0"
    # cost basis 0.41/share -> open cost 4.10, marked 3.00
    assert report.pnl["open_cost"] == "4.10"
    assert report.pnl["unrealized_pnl_marked"] == "-1.10"
    assert report.pnl["marked_pnl_vs_bankroll"] == "-1.10"
    assert report.exposure["one_leg_markets"] == ["m1"]
    assert any("one-leg" in caveat for caveat in report.caveats)


def test_unmarked_position_is_valued_at_cost_and_flagged(database):
    ledger = open_run(database)
    buy(ledger, "yes", "10", "0.40", "0.10")

    report = build_report(database, "r1")

    assert report.pnl["positions_without_mark"] == 1
    assert report.pnl["unrealized_pnl_marked"] == "0.00"
    assert any("no mark" in caveat for caveat in report.caveats)


def test_partial_fill_and_unfilled_attempts_are_counted(database):
    ledger = open_run(database)
    intent = OrderIntent(
        intent_id="i-part", market_id="m1", token_id="yes", outcome="yes", side="buy", quantity=Decimal(10),
        limit_price=Decimal("0.4"), decision_at=NOW, expires_at=NOW + timedelta(seconds=30),
        risk_constraints={"net_edge": "0.05"},
    )
    ledger.record_intent("r1", intent)
    ledger.record_fill("r1", Fill(
        fill_id="f-part", intent_id="i-part", market_id="m1", token_id="yes", quantity=Decimal(4),
        price=Decimal("0.4"), fee=Decimal(0), filled_at=NOW,
    ))
    ledger.record_intent("r1", intent.model_copy(update={"intent_id": "i-none"}))

    report = build_report(database, "r1")

    assert report.execution["partial_fills"] == 1
    assert report.execution["partial_fill_rate"] == "1"
    assert report.execution["attempts_without_fill"] == 1


def test_rejections_and_gates_are_counted_by_reason(database):
    open_run(database)
    decisions = RiskDecisionRepository(database)
    for index, reason in enumerate([RiskReason.INSUFFICIENT_EDGE, RiskReason.INSUFFICIENT_EDGE, RiskReason.EXCESSIVE_SPREAD]):
        decisions.record("r1", RiskDecision(
            intent_id=f"x{index}", market_id="m1", allowed=False, reason=reason, evaluated_at=NOW))
    allowed = RiskDecision(intent_id="ok", market_id="m1", allowed=True, evaluated_at=NOW)
    decisions.record("r1", allowed)
    decisions.record("r1", allowed.model_copy(update={"intent_id": "gated", "blocked_by": "pair_in_flight"}))

    report = build_report(database, "r1")

    assert report.decisions["total"] == 5
    assert report.decisions["allowed"] == 2
    assert report.decisions["rejected_by_reason"] == {"excessive_spread": 1, "insufficient_edge": 2}
    assert report.decisions["gated_by"] == {"pair_in_flight": 1}


def test_net_edge_distribution_and_sample_caveats(database):
    from prediction_engine.domain import Opportunity

    open_run(database)
    repo = OpportunityRepository(database)
    for index, edge in enumerate(["0.01", "0.03", "0.05"]):
        repo.record("r1", Opportunity(
            opportunity_id=f"o{index}", market_id="m1", strategy="complete_set", observed_at=NOW,
            gross_edge=Decimal(edge), net_edge=Decimal(edge), size=Decimal(1), causal_event_id=f"e{index}",
        ))

    report = build_report(database, "r1")

    assert report.opportunities["seen"] == 3
    assert report.opportunities["net_edge"] == {"min": "0.01", "median": "0.03", "mean": "0.03", "max": "0.05"}
    assert report.opportunities["by_strategy"] == {"complete_set": 3}
    assert any("fills (<" in caveat for caveat in report.caveats)
    assert any("market(s) traded" in caveat for caveat in report.caveats)


@pytest.mark.asyncio
async def test_sensitivity_lists_every_latency_without_picking_a_best(tmp_path):
    await run_service(build_service(tmp_path, connections=[ScriptedConnection(crossing_messages())]))
    start, end = datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)

    import asyncio

    rows = await asyncio.to_thread(
        build_sensitivity, make_config(tmp_path), tmp_path / "paper.db", start, end, [500, 60_000, 100],
    )

    assert [row.latency_ms for row in rows] == [500, 60_000, 100], "rows keep the requested order"
    assert rows[0].fills > 0
    assert rows[1].fills == 0, "a latency beyond the book age bound must stop the fills"
    assert rows[0].fills == rows[2].fills
