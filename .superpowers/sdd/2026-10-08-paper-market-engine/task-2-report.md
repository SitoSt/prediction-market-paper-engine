# Task 2 implementation report: domain types and book synchronization

## Result

Implemented the shared paper-market domain contracts under `src/prediction_engine/domain/` and focused coverage in `tests/test_domain.py`.

- Added strict Pydantic models for markets, event envelopes, snapshots/deltas, opportunities, order intents, fills, positions, fee schedules, and strategy runs.
- Normalized timezone-aware timestamps to UTC and reject naive timestamps. Decimal values are used for prices, quantities, fees, bankroll, and edge values.
- Binary markets require exactly two distinct outcome and token identifiers and retain rules, resolution source, tick/minimum sizes, status, and optional fee metadata.
- Book snapshots retain levels in best-price-first order. Book deltas apply sequential updates, remove levels at zero size, classify repeated/old sequence numbers as duplicates, and require resynchronization on gaps or token mismatch.
- Provider additions remain in `MarketEvent.raw_payload`; normalized envelope fields remain required and unknown top-level fields remain rejected.
- No wallet, credential, or live-order capability was added.

## Test-first evidence

The new focused test module first failed collection with `ModuleNotFoundError: No module named 'prediction_engine.domain'`. After the first implementation, adding signed-edge coverage exposed an overly restrictive nonnegative edge type; the model was corrected to allow finite signed edges. The final focused suite passed.

## Verification

- `python3 -m pytest -q tests/test_domain.py` — 10 passed.
- `python3 -m pytest -q` — 25 passed.
- `python3 -m ruff check src/prediction_engine/domain tests/test_domain.py` — all checks passed.
- `git diff --check` — passed.

## Review notes

`FeeSchedule` is optional on `Market` because fee availability is market metadata and later execution logic must not assume a fee when absent. The fee formula is preserved as provider/configuration metadata; calculation belongs to a later execution task. Opportunity `gross_edge` and `net_edge` allow negative finite values so uneconomic opportunities remain representable. `Position.realized_pnl` likewise allows signed values.

The book state is intentionally scoped to one token's book and does not implement persistence, provider parsing, or feed reconnection; those are separate tasks. No external or live market connections were used.
