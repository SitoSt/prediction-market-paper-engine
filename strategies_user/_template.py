"""Strategy template and tiny worked example (paper only; deterministic; no clock, no network).

HOW TO USE: copy this file to ``strategies_user/my_idea.py`` (files starting
with ``_`` are NOT auto-registered), rename the class and ``name``, then::

    prediction-engine strategies
    prediction-engine replay --strategy my-idea --from ... --to ...

or load it explicitly without copying:
``--strategy-module strategies_user/_template.py:TopOfBookUnderround``.
Loading runs this file as local Python with your user's privileges.

CONTRACT (see ``prediction_engine.strategies.base.Strategy``)
* ``name`` (lowercase ``[a-z0-9_-]``) and ``version`` (bump it when logic changes),
  ``config_identity`` (stable string of every parameter) and
  ``on_event(event, context) -> Sequence[OrderIntent]``.
* Pure function of ``(event, context)`` plus your own state. NEVER read the clock
  (use ``context.now``); never touch the network or files. Replay must give
  identical output for identical input.
* ``context`` holds the market and, per token, a ``BookObservation`` (check
  ``connected``/``synchronized`` and age against ``context.now`` yourself) and
  optionally ``reference`` prices. Use ``Decimal``, never ``float``, for money.
* IDS ARE CONTENT-DERIVED: build ``intent_id`` from a hash of what caused the
  intent (market id, causal event id, quantity), never from time or a counter,
  so a resumed or replayed run recognizes intents it already filled.
* ``risk_constraints["net_edge"]`` is REQUIRED on every intent: your estimate of
  the total net edge of the whole trade in quote currency AFTER fees and
  reserves (not per share). The risk engine rejects the intent when it is below
  ``[risk] minimum_net_edge`` or missing; that gate is authoritative. Also set
  ``opportunity_id`` and, for multi-leg trades, a shared ``pair_id``.
* Emit only bounded paper ``OrderIntent`` objects. Nothing executable ever comes
  from an LLM; ideas become code you read, then pass through the risk gate.

The worked example is a TOY: it looks at the best ask of each outcome and buys
both when they sum to less than 1 minus a margin. It ignores depth beyond the
top level, so it can be optimistic; ``complete_set`` is the fuller version.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

from prediction_engine.domain import MarketEvent, OrderIntent
from prediction_engine.strategies import StrategyContext


class TopOfBookUnderround:
    name = "example-underround"
    version = "0.1.0"

    def __init__(self, *, margin: str = "0.03", max_size: str = "5", fee_per_share: str = "0.01"):
        self._margin = Decimal(margin)
        self._max_size = Decimal(max_size)
        self._fee_per_share = Decimal(fee_per_share)  # flat guess; use the market fee schedule for real work

    @property
    def config_identity(self) -> str:
        return f"margin={self._margin};max_size={self._max_size};fee_per_share={self._fee_per_share}"

    def on_event(self, event: MarketEvent, context: StrategyContext) -> Sequence[OrderIntent]:
        if event.event_type not in {"book_snapshot", "book_delta"} or context.market.status != "open":
            return []
        best: list[tuple[Decimal, Decimal]] = []
        for token_id in context.market.token_ids:
            observation = context.books[token_id]
            if not (observation.connected and observation.synchronized and observation.snapshot and observation.snapshot.asks):
                return []
            price = min(observation.snapshot.asks)
            best.append((price, observation.snapshot.asks[price]))
        quantity = min(self._max_size, best[0][1], best[1][1])
        if quantity < context.market.minimum_size:
            return []
        cost = best[0][0] + best[1][0]
        net_edge = quantity * (Decimal(1) - cost - 2 * self._fee_per_share)
        if cost >= Decimal(1) - self._margin or net_edge <= 0:
            return []
        causal = event.event_id or f"{event.source}:{event.event_type}:{event.provider_timestamp.isoformat()}"
        digest = hashlib.sha256(f"{context.market.market_id}|{causal}|{quantity}".encode()).hexdigest()[:16]
        opportunity_id = f"{self.name}-{digest}"
        constraints = {"net_edge": net_edge, "opportunity_id": opportunity_id, "pair_id": opportunity_id,
                       "strategy": self.name, "strategy_version": self.version}
        return [
            OrderIntent(
                intent_id=f"{opportunity_id}:{token_id}", market_id=context.market.market_id, token_id=token_id,
                outcome=outcome, side="buy", quantity=quantity, limit_price=price,
                decision_at=context.now, expires_at=context.now + timedelta(seconds=30),
                risk_constraints=dict(constraints),
            )
            for token_id, outcome, (price, _) in zip(context.market.token_ids, context.market.outcomes, best, strict=True)
        ]
