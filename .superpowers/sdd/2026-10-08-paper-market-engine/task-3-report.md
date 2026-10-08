# Task 3 report: SQLite event log and paper ledger

## Delivered

- Added SQLite schema version 1 and migration tracking for runs, markets, raw events, book projections, reference prices, opportunities, intents, fills, positions, and metrics.
- Added WAL-backed database open/close, checkpoint, and SQLite online-backup support for a persistent volume.
- Added append-only, idempotent raw event storage with separate provider and receive timestamps and deterministic replay ordering: provider timestamp, provider sequence, receive timestamp, insertion id.
- Added market, book, reference-price, opportunity, and ledger repositories. Decimal values are serialized as text; position arithmetic is calculated with `Decimal` in Python.
- Added transactional, fill-idempotent ledger writes. A failed position update rolls back the inserted fill.

## Verification

- `python3 -m pytest -q tests/test_storage.py` — 10 passed.
- `python3 -m pytest -q` — 52 passed.
- `git diff --check` — no whitespace errors.

## Self-review

- Checked each required v1 table and the market/time, run/time, event-type/time, and sequence indexes in the schema.
- Checked that raw events are never updated and that a retry with an existing fill id exits before changing the position.

## Follow-up considerations

- The v1 repositories intentionally have no venue calls or live-execution behavior.
- Future schema revisions should add a new numbered migration rather than modifying the v1 schema.

## Round 1 corrections

- Added schema migration 2 with a unique `dedupe_key` for every raw event. Events carrying a provider ID deduplicate by source and ID; events without one use a SHA-256 digest of the captured envelope and payload. Two genuinely separate anonymous events with identical captured fields cannot be distinguished and therefore coalesce. SHA-256 collisions are theoretically possible but negligible; providers should supply an event ID whenever possible.
- Position arithmetic now uses an explicit 50-digit, `ROUND_HALF_EVEN` Decimal context, so cost basis and realized PnL do not inherit a caller's mutable Decimal precision or rounding mode.

## Round 2 correction

- Anonymous-event identities deliberately exclude the local receive timestamp. A retry captured later therefore coalesces with its original provider message while the first event's provider and receive timestamps remain preserved. Separate provider messages with the same source, type, provider timestamp, sequence, schema version, and payload remain indistinguishable without a provider event ID and intentionally coalesce.

### TDD evidence

- Red: temporarily including `received_timestamp` in the anonymous identity made `python3 -m pytest -q tests/test_storage.py -k anonymous_event_retry_with_new_receive_time_is_idempotent` fail with `assert True is False` at `assert events.append(retry) is False` (`1 failed, 9 deselected`).
- Green: restoring the stable-field identity made the same focused command pass (`1 passed, 9 deselected`).
