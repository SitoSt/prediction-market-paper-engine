"""Repositories that preserve raw inputs and build paper-ledger projections."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Any

from prediction_engine.domain import (
    BookDelta,
    BookSnapshot,
    Fill,
    Market,
    MarketEvent,
    Opportunity,
    OrderIntent,
    Position,
    ReferencePrice,
    StrategyRun,
)
from prediction_engine.risk import RiskDecision

from .database import Database, event_dedupe_key

LEDGER_DECIMAL_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _now() -> str:
    return _timestamp(datetime.now(UTC))


def _json(model: Any) -> str:
    if hasattr(model, "model_dump"):
        model = model.model_dump(mode="json")
    return json.dumps(model, separators=(",", ":"), sort_keys=True)


@dataclass(frozen=True)
class LoadedRun:
    run: StrategyRun
    intents: list[OrderIntent]
    fills: list[Fill]
    positions: list[Position]


@dataclass(frozen=True)
class PortfolioState:
    """Cash, reserved capital, and EUR conversion metadata for one paper run."""

    run_id: str
    cash: Decimal
    reserved: Decimal
    eur_per_quote: Decimal | None
    conversion_at: datetime | None


PAYOUT_PER_SHARE = Decimal(1)


class EventRepository:
    def __init__(self, database: Database):
        self.database = database

    def append(self, event: MarketEvent) -> bool:
        dedupe_key = event_dedupe_key(
            event_id=event.event_id, event_type=event.event_type, raw_payload=event.raw_payload,
            provider_timestamp=_timestamp(event.provider_timestamp), source=event.source,
            schema_version=event.schema_version, sequence=event.sequence,
        )
        cursor = self.database.connection.execute(
            """INSERT INTO raw_events(event_id, event_type, raw_payload_json, provider_timestamp,
               received_timestamp, source, schema_version, provider_sequence, inserted_at, dedupe_key)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(dedupe_key) DO NOTHING""",
            (event.event_id, event.event_type, _json(event.raw_payload), _timestamp(event.provider_timestamp),
             _timestamp(event.received_timestamp), event.source, event.schema_version, event.sequence, _now(), dedupe_key),
        )
        return cursor.rowcount == 1

    def iter_range(self, start: datetime, end: datetime) -> Iterator[MarketEvent]:
        rows = self.database.connection.execute(
            """SELECT * FROM raw_events WHERE provider_timestamp >= ? AND provider_timestamp <= ?
               ORDER BY provider_timestamp, provider_sequence IS NULL, provider_sequence, received_timestamp, event_row_id""",
            (_timestamp(start), _timestamp(end)),
        )
        for row in rows:
            yield MarketEvent(
                event_id=row["event_id"], event_type=row["event_type"], raw_payload=json.loads(row["raw_payload_json"]),
                provider_timestamp=row["provider_timestamp"], received_timestamp=row["received_timestamp"],
                source=row["source"], schema_version=row["schema_version"], sequence=row["provider_sequence"],
            )


    def iter_replay(self, start: datetime, end: datetime) -> Iterator[MarketEvent]:
        """Events received in ``[start, end]`` in the order the live pipeline processed them.

        Every event is persisted before it is routed, so ``event_row_id`` is the
        live processing order; receipt time leads so the stream merges correctly
        with reference prices. Tie-break at equal receipt time: insertion id.
        """
        rows = self.database.connection.execute(
            """SELECT * FROM raw_events WHERE received_timestamp >= ? AND received_timestamp <= ?
               ORDER BY received_timestamp, event_row_id""",
            (_timestamp(start), _timestamp(end)),
        )
        for row in rows:
            yield MarketEvent(
                event_id=row["event_id"], event_type=row["event_type"], raw_payload=json.loads(row["raw_payload_json"]),
                provider_timestamp=row["provider_timestamp"], received_timestamp=row["received_timestamp"],
                source=row["source"], schema_version=row["schema_version"], sequence=row["provider_sequence"],
            )


class MarketRepository:
    def __init__(self, database: Database):
        self.database = database

    def load_all(self) -> list[Market]:
        """Every discovered market as last stored, in a stable order."""
        rows = self.database.connection.execute("SELECT market_json FROM markets ORDER BY market_id")
        return [Market.model_validate_json(row["market_json"]) for row in rows]

    def upsert(self, market: Market) -> None:
        self.database.connection.execute(
            """INSERT INTO markets(market_id, market_json, status, opens_at, closes_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(market_id) DO UPDATE SET market_json=excluded.market_json, status=excluded.status,
               opens_at=excluded.opens_at, closes_at=excluded.closes_at, updated_at=excluded.updated_at""",
            (market.market_id, _json(market), market.status,
             _timestamp(market.opens_at) if market.opens_at else None,
             _timestamp(market.closes_at) if market.closes_at else None, _now()),
        )


class BookRepository:
    def __init__(self, database: Database):
        self.database = database

    def record_snapshot(
        self, market_id: str, snapshot: BookSnapshot, provider_timestamp: datetime,
        received_timestamp: datetime, source_event_id: str | None = None,
    ) -> None:
        self.database.connection.execute(
            """INSERT INTO book_snapshots(market_id, token_id, sequence, provider_timestamp, received_timestamp,
               book_json, source_event_id) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (market_id, snapshot.token_id, snapshot.sequence, _timestamp(provider_timestamp),
             _timestamp(received_timestamp), _json(snapshot), source_event_id),
        )

    def record_delta(
        self, market_id: str, delta: BookDelta, provider_timestamp: datetime,
        received_timestamp: datetime, source_event_id: str | None = None,
    ) -> None:
        self.database.connection.execute(
            """INSERT INTO book_deltas(market_id, token_id, sequence, provider_timestamp, received_timestamp,
               delta_json, source_event_id) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (market_id, delta.token_id, delta.sequence, _timestamp(provider_timestamp),
             _timestamp(received_timestamp), _json(delta), source_event_id),
        )


class ReferencePriceRepository:
    def __init__(self, database: Database):
        self.database = database

    def record(
        self, symbol: str, provider: str, value_kind: str, price: Decimal,
        provider_timestamp: datetime, received_timestamp: datetime, metadata: dict[str, Any] | None = None,
    ) -> None:
        self.database.connection.execute(
            """INSERT INTO reference_prices(symbol, provider, value_kind, price, provider_timestamp,
               received_timestamp, metadata_json) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (symbol, provider, value_kind, str(price), _timestamp(provider_timestamp),
             _timestamp(received_timestamp), _json(metadata or {})),
        )


    def iter_range(self, start: datetime, end: datetime) -> Iterator[ReferencePrice]:
        """Reference prices received in ``[start, end]``, in receipt order (insertion id breaks ties)."""
        rows = self.database.connection.execute(
            """SELECT * FROM reference_prices WHERE received_timestamp >= ? AND received_timestamp <= ?
               ORDER BY received_timestamp, reference_id""",
            (_timestamp(start), _timestamp(end)),
        )
        for row in rows:
            metadata = json.loads(row["metadata_json"])
            yield ReferencePrice(
                symbol=row["symbol"], provider=row["provider"], source=metadata.get("source") or row["provider"],
                value_kind=row["value_kind"], price=Decimal(row["price"]),
                provider_timestamp=row["provider_timestamp"], received_timestamp=row["received_timestamp"],
                is_snapshot=bool(metadata.get("is_snapshot", False)),
            )


class OpportunityRepository:
    def __init__(self, database: Database):
        self.database = database

    def record(self, run_id: str, opportunity: Opportunity) -> bool:
        cursor = self.database.connection.execute(
            """INSERT INTO opportunities(opportunity_id, run_id, market_id, observed_at, opportunity_json)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT(run_id, opportunity_id) DO NOTHING""",
            (opportunity.opportunity_id, run_id, opportunity.market_id, _timestamp(opportunity.observed_at), _json(opportunity)),
        )
        return cursor.rowcount == 1


class RiskDecisionRepository:
    """Persists every risk decision so reports can count rejections by reason.

    Allowed and rejected decisions are stored alike with stable reason codes; a
    rejected intent never enters the ``intents`` table, so the ledger keeps
    only executed intents.
    """

    def __init__(self, database: Database):
        self.database = database

    def record(self, run_id: str, decision: RiskDecision) -> bool:
        cursor = self.database.connection.execute(
            """INSERT INTO risk_decisions(run_id, intent_id, market_id, allowed, reason_code,
               tripped_by, evaluated_at, detail, decision_json, blocked_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, decision.intent_id, decision.market_id, 1 if decision.allowed else 0,
             decision.reason.value if decision.reason else None,
             decision.tripped_by.value if decision.tripped_by else None,
             _timestamp(decision.evaluated_at), decision.detail, _json(decision), decision.blocked_by),
        )
        return cursor.rowcount == 1

    def list_decisions(self, run_id: str) -> list[RiskDecision]:
        rows = self.database.connection.execute(
            "SELECT decision_json FROM risk_decisions WHERE run_id = ? ORDER BY evaluated_at, decision_id", (run_id,)
        )
        return [RiskDecision.model_validate_json(row["decision_json"]) for row in rows]


class LedgerRepository:
    def __init__(self, database: Database):
        self.database = database

    def record_run(self, run: StrategyRun) -> bool:
        cursor = self.database.connection.execute(
            """INSERT INTO runs(run_id, strategy, strategy_version, started_at, ended_at, bankroll, status,
               metrics_json, stop_reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(run_id) DO NOTHING""",
            (run.run_id, run.strategy, run.strategy_version, _timestamp(run.started_at),
             _timestamp(run.ended_at) if run.ended_at else None, str(run.bankroll), run.status,
             _json(run.metrics), run.stop_reason, _now()),
        )
        return cursor.rowcount == 1

    def record_intent(self, run_id: str, intent: OrderIntent) -> bool:
        cursor = self.database.connection.execute(
            """INSERT INTO intents(intent_id, run_id, market_id, token_id, decision_at, intent_json)
               VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(run_id, intent_id) DO NOTHING""",
            (intent.intent_id, run_id, intent.market_id, intent.token_id, _timestamp(intent.decision_at), _json(intent)),
        )
        return cursor.rowcount == 1

    def open_portfolio(
        self, run_id: str, cash: Decimal, *,
        eur_per_quote: Decimal | None = None, conversion_at: datetime | None = None,
    ) -> bool:
        """Seed a run's paper cash in the venue's native quote currency."""
        cursor = self.database.connection.execute(
            """INSERT INTO portfolio(run_id, cash, reserved, eur_per_quote, conversion_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(run_id) DO NOTHING""",
            (run_id, str(cash), str(Decimal(0)),
             str(eur_per_quote) if eur_per_quote is not None else None,
             _timestamp(conversion_at) if conversion_at is not None else None, _now()),
        )
        return cursor.rowcount == 1

    def portfolio(self, run_id: str) -> PortfolioState:
        row = self.database.connection.execute("SELECT * FROM portfolio WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"no open portfolio for run {run_id}")
        return PortfolioState(
            run_id=run_id, cash=Decimal(row["cash"]), reserved=Decimal(row["reserved"]),
            eur_per_quote=Decimal(row["eur_per_quote"]) if row["eur_per_quote"] is not None else None,
            conversion_at=datetime.fromisoformat(row["conversion_at"]) if row["conversion_at"] is not None else None,
        )

    def set_conversion(self, run_id: str, eur_per_quote: Decimal, conversion_at: datetime) -> None:
        if eur_per_quote < 0:
            raise ValueError(f"eur_per_quote must be non-negative: {eur_per_quote}")
        cursor = self.database.connection.execute(
            "UPDATE portfolio SET eur_per_quote = ?, conversion_at = ?, updated_at = ? WHERE run_id = ?",
            (str(eur_per_quote), _timestamp(conversion_at), _now(), run_id),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"no open portfolio for run {run_id}")

    def mark_position(self, run_id: str, market_id: str, token_id: str, mark_price: Decimal, marked_at: datetime) -> None:
        if not (Decimal(0) <= mark_price <= Decimal(1)):
            raise ValueError(f"mark_price must be within [0, 1]: {mark_price}")
        cursor = self.database.connection.execute(
            "UPDATE positions SET mark_price = ?, marked_at = ? WHERE run_id = ? AND market_id = ? AND token_id = ?",
            (str(mark_price), _timestamp(marked_at), run_id, market_id, token_id),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"unknown position for run {run_id}: {market_id}/{token_id}")

    def resolve_market(self, run_id: str, market_id: str, winning_token_id: str, resolved_at: datetime) -> Decimal:
        """Settle every open position in a market at the structural binary payout.

        A winning share pays one unit of quote currency and a losing share pays
        zero; realized PnL moves by ``payout - cost_basis * quantity``. Positions
        are marked closed (quantity zero, exposure cleared) and the payout
        credits cash in the same transaction. Re-running is a no-op because
        closed positions carry no quantity.
        """
        connection = self.database.connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            portfolio_row = connection.execute("SELECT cash FROM portfolio WHERE run_id = ?", (run_id,)).fetchone()
            if portfolio_row is None:
                raise ValueError(f"no open portfolio for run {run_id}")
            rows = connection.execute(
                "SELECT token_id, quantity, cost_basis, realized_pnl FROM positions "
                "WHERE run_id = ? AND market_id = ? ORDER BY token_id",
                (run_id, market_id),
            ).fetchall()
            if not rows:
                raise ValueError(f"unknown market for run {run_id}: {market_id}")
            cash = Decimal(portfolio_row["cash"])
            total_payout = Decimal(0)
            with localcontext(LEDGER_DECIMAL_CONTEXT):
                for row in rows:
                    quantity = Decimal(row["quantity"])
                    if quantity == 0:
                        continue
                    cost_basis = Decimal(row["cost_basis"])
                    realized = Decimal(row["realized_pnl"]) if row["realized_pnl"] is not None else Decimal(0)
                    payout = quantity * PAYOUT_PER_SHARE if row["token_id"] == winning_token_id else Decimal(0)
                    realized += payout - (cost_basis * quantity)
                    total_payout += payout
                    cash += payout
                    connection.execute(
                        "UPDATE positions SET quantity = ?, realized_pnl = ?, exposed = 0, potential_loss = '0', "
                        "updated_at = ? WHERE run_id = ? AND market_id = ? AND token_id = ?",
                        (str(Decimal(0)), str(realized), _timestamp(resolved_at), run_id, market_id, row["token_id"]),
                    )
            reserved = self._recompute_reserved(connection, run_id)
            connection.execute(
                "UPDATE portfolio SET cash = ?, reserved = ?, updated_at = ? WHERE run_id = ?",
                (str(cash), str(reserved), _timestamp(resolved_at), run_id),
            )
            connection.execute("COMMIT")
            return total_payout
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    def has_fills(self, run_id: str, intent_id: str) -> bool:
        """Whether any fill already exists for an intent in this run.

        The orchestrator uses this to skip re-executing an intent after a
        restart; the executor's in-memory attempt state does not survive a
        restart and a divergent book would otherwise produce phantom fills.
        It only matches an intent id that is reproduced exactly: the real
        strategies embed the event time in their ids, so a resumed run that sees
        new events is guarded by the orchestrator's held-pair gate instead.
        """
        row = self.database.connection.execute(
            "SELECT 1 FROM fills WHERE run_id = ? AND intent_id = ? LIMIT 1", (run_id, intent_id)
        ).fetchone()
        return row is not None

    def open_positions(self, run_id: str) -> list[Position]:
        """Positions with non-zero quantity, for exposure and equity snapshots."""
        rows = self.database.connection.execute(
            "SELECT * FROM positions WHERE run_id = ? ORDER BY market_id, token_id", (run_id,)
        ).fetchall()
        with localcontext(LEDGER_DECIMAL_CONTEXT):
            return [
                Position(
                    position_id=f"{row['run_id']}:{row['market_id']}:{row['token_id']}",
                    market_id=row["market_id"], token_id=row["token_id"], outcome=row["outcome"],
                    quantity=row["quantity"], cost_basis=row["cost_basis"], updated_at=row["updated_at"],
                    realized_pnl=row["realized_pnl"], exposed=bool(row["exposed"]),
                    potential_loss=row["potential_loss"], mark_price=row["mark_price"], marked_at=row["marked_at"],
                )
                for row in rows
                if Decimal(row["quantity"]) != 0
            ]

    def close_run(self, run_id: str, *, ended_at: datetime, status: str, stop_reason: str | None) -> None:
        """Mark a paper run finished so restart/report logic sees the lifecycle end."""
        cursor = self.database.connection.execute(
            "UPDATE runs SET ended_at = ?, status = ?, stop_reason = ? WHERE run_id = ?",
            (_timestamp(ended_at), status, stop_reason, run_id),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"unknown run: {run_id}")

    def reopen_run(self, run_id: str) -> None:
        """Return a finished run to ``running`` for a resume, keeping its identity and start time."""
        cursor = self.database.connection.execute(
            "UPDATE runs SET ended_at = NULL, status = 'running', stop_reason = NULL WHERE run_id = ?",
            (run_id,),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"unknown run: {run_id}")

    def record_fill(self, run_id: str, fill: Fill) -> bool:
        connection = self.database.connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = connection.execute(
                "SELECT 1 FROM fills WHERE fill_id = ? AND run_id = ?", (fill.fill_id, run_id)
            ).fetchone()
            if existing:
                connection.execute("COMMIT")
                return False
            intent_row = connection.execute(
                "SELECT intent_json FROM intents WHERE intent_id = ? AND run_id = ?", (fill.intent_id, run_id)
            ).fetchone()
            if intent_row is None:
                raise ValueError(f"unknown intent for run {run_id}: {fill.intent_id}")
            intent = OrderIntent.model_validate_json(intent_row["intent_json"])
            if intent.market_id != fill.market_id or intent.token_id != fill.token_id:
                raise ValueError("fill does not match its intent market and token")
            portfolio_row = connection.execute(
                "SELECT cash FROM portfolio WHERE run_id = ?", (run_id,)
            ).fetchone()
            if portfolio_row is None:
                raise ValueError(f"no open portfolio for run {run_id}")
            connection.execute(
                """INSERT INTO fills(fill_id, run_id, intent_id, market_id, token_id, filled_at, quantity, price, fee, fill_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (fill.fill_id, run_id, fill.intent_id, fill.market_id, fill.token_id, _timestamp(fill.filled_at),
                 str(fill.quantity), str(fill.price), str(fill.fee), _json(fill)),
            )
            cash = self._apply_fill(connection, run_id, intent, fill, Decimal(portfolio_row["cash"]))
            reserved = self._recompute_reserved(connection, run_id)
            connection.execute(
                "UPDATE portfolio SET cash = ?, reserved = ?, updated_at = ? WHERE run_id = ?",
                (str(cash), str(reserved), _timestamp(fill.filled_at), run_id),
            )
            connection.execute("COMMIT")
            return True
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    def _apply_fill(self, connection, run_id: str, intent: OrderIntent, fill: Fill, cash: Decimal) -> Decimal:
        current = connection.execute(
            "SELECT quantity, cost_basis, realized_pnl FROM positions WHERE run_id = ? AND market_id = ? AND token_id = ?",
            (run_id, fill.market_id, fill.token_id),
        ).fetchone()
        quantity = Decimal(current["quantity"]) if current else Decimal(0)
        cost_basis = Decimal(current["cost_basis"]) if current else Decimal(0)
        realized = Decimal(current["realized_pnl"]) if current and current["realized_pnl"] is not None else Decimal(0)
        # Ledger values use this fixed precision and banker's rounding regardless of a caller's Decimal context.
        with localcontext(LEDGER_DECIMAL_CONTEXT):
            if intent.side == "buy":
                cost = (fill.quantity * fill.price) + fill.fee
                if cash < cost:
                    raise ValueError(f"insufficient paper cash for run {run_id}: need {cost}, have {cash}")
                cash -= cost
                new_quantity = quantity + fill.quantity
                new_cost_basis = ((quantity * cost_basis) + (fill.quantity * fill.price) + fill.fee) / new_quantity
            else:
                if fill.quantity > quantity:
                    raise ValueError("sell fill exceeds open paper position")
                cash += (fill.quantity * fill.price) - fill.fee
                new_quantity = quantity - fill.quantity
                new_cost_basis = cost_basis
                realized += ((fill.price - cost_basis) * fill.quantity) - fill.fee
        connection.execute(
            """INSERT INTO positions(run_id, market_id, token_id, outcome, quantity, cost_basis, realized_pnl,
               exposed, potential_loss, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(run_id, market_id, token_id) DO UPDATE SET outcome=excluded.outcome,
               quantity=excluded.quantity, cost_basis=excluded.cost_basis, realized_pnl=excluded.realized_pnl,
               exposed=excluded.exposed, potential_loss=excluded.potential_loss, updated_at=excluded.updated_at""",
            (run_id, fill.market_id, fill.token_id, intent.outcome, str(new_quantity), str(new_cost_basis),
             str(realized), 0, "0", _timestamp(fill.filled_at)),
        )
        self._recompute_market_exposure(connection, run_id, fill.market_id)
        return cash

    def _recompute_market_exposure(self, connection, run_id: str, market_id: str) -> None:
        """Rebalance exposure from quantities, independent of which strategy opened the legs.

        For every token in the market the naked quantity is the position minus the
        opposite token's quantity; only that excess is exposed, and it is reserved at
        the row's averaged cost basis. This nets any number of legs and ignores fully
        closed rows (quantity zero) instead of treating them as live hedges.
        """
        rows = connection.execute(
            "SELECT token_id, quantity, cost_basis FROM positions WHERE run_id = ? AND market_id = ?",
            (run_id, market_id),
        ).fetchall()
        quantities = {row["token_id"]: Decimal(row["quantity"]) for row in rows}
        with localcontext(LEDGER_DECIMAL_CONTEXT):
            for row in rows:
                quantity = quantities[row["token_id"]]
                sibling = sum(
                    (other for token, other in quantities.items() if token != row["token_id"]), Decimal(0)
                )
                excess = quantity - sibling
                exposed = excess > 0
                potential_loss = Decimal(row["cost_basis"]) * excess if exposed else Decimal(0)
                connection.execute(
                    "UPDATE positions SET exposed = ?, potential_loss = ? "
                    "WHERE run_id = ? AND market_id = ? AND token_id = ?",
                    (1 if exposed else 0, str(potential_loss), run_id, market_id, row["token_id"]),
                )

    def _recompute_reserved(self, connection, run_id: str) -> Decimal:
        rows = connection.execute(
            "SELECT potential_loss FROM positions WHERE run_id = ? AND exposed = 1", (run_id,)
        ).fetchall()
        with localcontext(LEDGER_DECIMAL_CONTEXT):
            return sum((Decimal(row["potential_loss"]) for row in rows), Decimal(0))

    def load_run(self, run_id: str) -> LoadedRun:
        row = self.database.connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown run: {run_id}")
        run = StrategyRun(
            run_id=row["run_id"], strategy=row["strategy"], strategy_version=row["strategy_version"],
            started_at=row["started_at"], ended_at=row["ended_at"], bankroll=row["bankroll"], status=row["status"],
            metrics=json.loads(row["metrics_json"]), stop_reason=row["stop_reason"],
        )
        intents = [OrderIntent.model_validate_json(item[0]) for item in self.database.connection.execute(
            "SELECT intent_json FROM intents WHERE run_id = ? ORDER BY decision_at, intent_id", (run_id,)
        )]
        fills = [Fill.model_validate_json(item[0]) for item in self.database.connection.execute(
            "SELECT fill_json FROM fills WHERE run_id = ? ORDER BY filled_at, fill_id", (run_id,)
        )]
        positions = [Position(
            position_id=f"{item['run_id']}:{item['market_id']}:{item['token_id']}", market_id=item["market_id"],
            token_id=item["token_id"], outcome=item["outcome"], quantity=item["quantity"],
            cost_basis=item["cost_basis"], updated_at=item["updated_at"], realized_pnl=item["realized_pnl"],
            exposed=bool(item["exposed"]), potential_loss=item["potential_loss"],
            mark_price=item["mark_price"], marked_at=item["marked_at"],
        ) for item in self.database.connection.execute(
            "SELECT * FROM positions WHERE run_id = ? ORDER BY market_id, token_id", (run_id,)
        )]
        return LoadedRun(run=run, intents=intents, fills=fills, positions=positions)
