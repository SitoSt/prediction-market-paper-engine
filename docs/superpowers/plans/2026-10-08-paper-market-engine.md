# Paper Market Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a continuously runnable Polymarket data collector and deterministic paper simulator that measures strategy performance after market-specific fees and realistic book execution.

**Architecture:** One asynchronous Python application with modular market/domain, feed, storage, strategy, risk, paper execution, replay, analysis, and CLI packages. Raw provider events are persisted before derived state; replay uses the same normalized events and deterministic strategy/execution interfaces as live paper mode. V1 has no trading endpoints or signing code.

**Tech Stack:** Python 3.12+, asyncio, httpx, WebSockets, Pydantic, SQLite, pytest, Docker optional.

**Spec:** `docs/superpowers/specs/2026-10-08-paper-market-engine-design.md`

## Global Constraints

- Python 3.12+.
- Use asyncio, httpx, WebSockets, Pydantic, and SQLite initially.
- Keep one modular application; no premature microservices.
- Paper mode is the only execution mode in V1; do not add order signing, private-key handling, or live order endpoints.
- Fees must come from per-market metadata/settings; unknown fee data blocks a positive-edge intent.
- Preserve raw provider events and provider/receive timestamps for audit and replay.
- Strategy logic is deterministic; an LLM never emits executable orders.
- Risk limits and kill switch apply from the first simulated order.
- No leverage and no automatic bankroll/risk scaling.
- Credentials stay outside Git and the database; missing reference-price credentials explicitly disables dependent strategies.
- No profitability claims based on a single market, day, or selected parameter set.

## Review Focus

- **Out-of-order or duplicate book deltas:** reject or resynchronize from a fresh snapshot; never silently construct a corrupt book.
- **Stale/disconnected feeds:** block new intents until a snapshot and valid timestamps are restored.
- **Missing or changed fee metadata:** mark costs unknown and reject simulated entry rather than assume zero fees.
- **Only one complete-set leg fills:** record the naked position and its risk/PnL; never count it as a completed arbitrage.
- **Restart during an open paper position:** restore the paper ledger without duplicating fills, then resynchronize market data.

---

## Proposed File Structure

```text
pyproject.toml                 Project metadata and runtime/dev dependencies
.gitignore                     Local data, secrets, caches, build outputs
.env.example                   Names and descriptions of optional read-only credentials
README.md                      Setup, record/replay/report usage, paper-only status
config/example.toml            Safe sample configuration for assets, limits, and strategies
src/prediction_engine/__init__.py
src/prediction_engine/__main__.py
src/prediction_engine/cli.py   record, replay, report commands and exit behavior
src/prediction_engine/config.py Typed configuration and validation
src/prediction_engine/domain/  Validated markets, events, books, intents, fills, ledgers
src/prediction_engine/feeds/   Market discovery, WebSocket clients, reference price adapter
src/prediction_engine/venues/  Polymarket identifiers, fee rules, market adapter
src/prediction_engine/storage/ SQLite schema, migrations, repositories, raw event log
src/prediction_engine/strategies/complete_set.py
src/prediction_engine/strategies/momentum.py
src/prediction_engine/strategies/base.py Strategy interface
src/prediction_engine/risk/    Limits, checks, kill switch
src/prediction_engine/execution/paper.py Depth-walking paper executor
src/prediction_engine/replay/  Timestamp-ordered deterministic event playback
src/prediction_engine/analysis/metrics.py and reports.py
tests/                         Unit and integration tests by package
data/.gitkeep                  Default local persistent-data directory
Dockerfile                     Optional single-process runtime image
```

## Implementation Tasks

### Task 1: Project shell, configuration, and safe defaults

**Files:** Create the project metadata, package entry point, CLI/config modules, `.gitignore`, `.env.example`, `config/example.toml`, `README.md`, and initial test modules.

**Interfaces:** `load_config(path: Path | None) -> AppConfig`; `AppConfig` contains asset list, data directory, feed settings, strategy settings, paper bankrolls, risk limits, latency, and mode. CLI supports `record`, `replay`, and `report`; default mode is paper/record, with no live mode enum.

- [ ] Define package metadata for Python 3.12+, runtime dependencies, and development dependencies.
- [ ] Define Pydantic models for config, including default assets BTC, ETH, SOL, XRP, DOGE, HYPE, BNB; paper bankrolls 50 and 100 EUR; and safe feed timeout/reconnect settings.
- [ ] Reject unknown mode values and any config key implying real execution; ensure credentials are optional environment inputs and excluded from repr/logging.
- [ ] Add CLI parser with `record`, `replay --from/--to --speed`, and `report --run-id`; each subcommand fails with a clear message until its service is implemented.
- [ ] Add sample config with conservative placeholder thresholds clearly labelled experimental, and document that no strategy is proven.
- [ ] Check in empty `data/.gitkeep`; ignore SQLite databases, WAL files, `.env`, caches, and build output.
- [ ] Add config and CLI tests for defaults, malformed values, unknown mode, and secret redaction.
- [ ] Review the generated tree and confirm no live-order dependency or wallet package is present.

### Task 2: Domain types and book synchronization

**Files:** Create domain modules for market, events, order book, opportunity, order intent, fills, positions, fees, and strategy run; add focused tests.

**Interfaces:** `Market`, `MarketEvent`, `BookSnapshot`, `BookDelta`, `BookState`, `Opportunity`, `OrderIntent`, `Fill`, `Position`, `FeeSchedule`, `StrategyRun`. `BookState.apply_snapshot(snapshot) -> None` and `BookState.apply_delta(delta) -> ApplyResult`; result indicates applied, duplicate, or resync-required.

- [ ] Define normalized, timezone-aware UTC models with Decimal prices/quantities and explicit token/outcome identifiers.
- [ ] Validate binary markets and preserve their rules, resolution source, tick size, minimum size, and fee metadata.
- [ ] Implement book snapshots sorted by price and deltas that reject sequence gaps, impossible negative sizes, and mismatched token ids.
- [ ] Define event envelope retaining raw JSON, provider timestamp, receive timestamp, source, schema version, and sequence/event id.
- [ ] Add tests for snapshot ordering, bid/ask updates, deletion at zero size, duplicate deltas, sequence gaps, invalid sizes, and timezone normalization.
- [ ] Confirm parser behavior for unknown provider fields: preserve raw payload and tolerate additive fields without weakening required-field checks.

### Task 3: SQLite event log and paper ledger

**Files:** Create storage schema/migrations, SQLite connection manager, raw event repository, market/book/reference repositories, opportunity/fill/position repositories, and storage tests.

**Interfaces:** `Database.open(path)`, `EventRepository.append(event)`, `EventRepository.iter_range(start, end)`, `LedgerRepository.record_intent(...)`, `record_fill(...)`, `load_run(run_id)`. Writes that represent a fill and its ledger update are transactional and idempotent by fill id.

- [ ] Create schema version 1 with tables for runs, markets, raw events, snapshots, deltas, reference prices, opportunities, intents, fills, positions, and metrics.
- [ ] Add indexes on market/time, run/time, event type/time, and provider sequence where applicable.
- [ ] Store prices/quantities losslessly as decimal text or scaled integers; never SQLite floating point for money arithmetic.
- [ ] Implement append-only raw-event writes and normalized projections, preserving provider and receive timestamps separately.
- [ ] Implement transactional, idempotent fill and position updates so retry/restart cannot duplicate a simulated fill.
- [ ] Add migration versioning and a backup/checkpoint method suitable for a persistent SQLite volume.
- [ ] Add tests for transaction rollback, duplicate event/fill handling, replay-order queries, migration, and reopen/recovery.

### Task 4: Polymarket discovery and public market feed

**Files:** Create venue metadata/fee adapter, market discovery client, public WebSocket market client, normalizers, and feed integration tests using saved fixture messages.

**Interfaces:** `MarketDiscovery.list_active_assets(assets) -> AsyncIterator[Market]`; `MarketFeed.subscribe(markets) -> AsyncIterator[MarketEvent]`; `FeeAdapter.schedule(market) -> FeeSchedule | UnknownFee`.

- [ ] Discover active five-minute Up/Down markets for configured assets and tolerate assets with no current market.
- [ ] Normalize initial books, book deltas, last trades, tick/fee changes, and market resolution/status events.
- [ ] Implement reconnect with bounded exponential backoff, heartbeat handling, subscription refresh, and explicit connection-state events.
- [ ] On reconnect, request/rebuild a fresh snapshot before allowing downstream deltas or strategy evaluation.
- [ ] Record provider timestamps and local receive timestamps as soon as each message is received.
- [ ] Treat fee changes as versioned metadata; return unknown when required rate/parameters are absent.
- [ ] Add fixture-based tests for each supported message type, unknown event types, reconnect/resync, malformed payload, and fee unknown/change.

### Task 5: Reference price and TWAP feed

**Files:** Create read-only reference feed adapter, auth configuration support, symbol map, normalized price model, and fixture tests.

**Interfaces:** `ReferencePriceFeed.subscribe(symbols) -> AsyncIterator[ReferencePrice]`; events identify source/provider and whether a value is spot or TWAP.

- [ ] Map the seven supported assets to provider symbols, keeping symbol mapping isolated from strategy code.
- [ ] Support authenticated read-only credentials through environment/config without storing or logging secrets.
- [ ] Normalize spot and TWAP messages with source and timestamps; handle snapshot/history messages and live updates.
- [ ] If credentials are absent or rejected, report the reference feed as unavailable and disable only dependent strategies while book collection continues.
- [ ] Reject stale/out-of-order prices for strategy evaluation and retain diagnostic events.
- [ ] Add fixture tests for symbols, TWAP/spot distinction, missing auth, secret redaction, stale price, and provider error.

### Task 6: Risk engine and intent gate

**Files:** Create risk limits, evaluation results, run state/kill switch, and tests.

**Interfaces:** `RiskEngine.evaluate(intent, market, book, portfolio, now) -> RiskDecision`; decision contains allow/reject and stable reason code. `RiskEngine.trip(reason)` blocks new intents until explicit reset in a new paper run.

- [ ] Implement per-order, per-market, aggregate exposure, daily loss, drawdown, minimum net edge/liquidity, maximum spread/slippage, maximum latency, and maximum data-age checks.
- [ ] Block on unresolved/invalid market rules, unknown fees, stale book/reference data, disconnected or unsynchronized feed, and invalid bankroll conversion.
- [ ] Persist each decision/rejection reason for later reports.
- [ ] Implement kill switch and circuit breaker that prevent later strategy intents in the run.
- [ ] Add tests for each limit boundary and for stale feed, unknown fee, unvalidated market, and tripped kill switch.

### Task 7: Strategy interface and complete-set detector

**Files:** Create strategy protocol, context, complete-set strategy, fee-aware depth calculator, and tests.

**Interfaces:** `Strategy.on_event(event, context) -> Sequence[OrderIntent]`; complete-set opportunity calculator consumes a validated binary market and both outcome books and returns `Opportunity | None` for configured size candidates.

- [ ] Define deterministic strategy protocol and version/config identity for every `StrategyRun`.
- [ ] Calculate executable cost by walking each outcome ask ladder for the same quantity; stop at available depth and configured max size.
- [ ] Calculate net payout minus both legs' acquisition costs, per-market fees, explicit execution reserve, and risk reserve; preserve every component.
- [ ] Require validated binary payout/rules, fresh synchronized books, open market, sufficient depth, and positive configured minimum net edge.
- [ ] Emit paired bounded intents tied to the opportunity id; never label the pair complete before fills confirm both legs.
- [ ] Add tests for no edge, positive gross but negative net edge, unequal depths, stale book, invalid market, fees at market-specific rates, and minimum-edge boundaries.

### Task 8: Momentum benchmark strategy

**Files:** Create configurable momentum strategy and tests.

**Interfaces:** `MomentumConfig(window_seconds, threshold_bps, delay_ms, max_price_age_ms, max_entry_price)`; strategy reads only normalized reference-price history and current market context and returns zero or one paper intent.

- [ ] Compute price change from the configured reference/TWAP window without using future data.
- [ ] Require threshold crossing, a corresponding active market/outcome, fresh reference/book data, and acceptable entry price after configured delay.
- [ ] Include signal inputs and strategy version in the opportunity for reproducibility.
- [ ] Ensure threshold tuning uses a calibration interval separate from held-out evaluation interval in replay/report workflow.
- [ ] Add tests for exact threshold boundary, insufficient history, stale inputs, delayed entry price cap, missing reference feed, and no look-ahead.

### Task 9: Paper executor and portfolio accounting

**Files:** Create paper executor, fee calculation, exposure/settlement accounting, and integration tests.

**Interfaces:** `PaperExecutor.execute(intent, decision_time, book_at_execution, fee_schedule) -> ExecutionResult`; result includes fills, unfilled amount, expiration/cancel reason, fee total, average price, and execution timestamp. Pair coordination records the two legs independently.

- [ ] Advance each intent by configured latency and select the book as of execution time; reject stale/missing execution books.
- [ ] Consume visible ask levels up to intent quantity and price cap; calculate average fill price, partial/unfilled quantity, and depth slippage.
- [ ] Apply the fee formula/settings for that market and persist exact schedule/version and calculation inputs per fill.
- [ ] Expire unfilled remainder after configured intent lifetime; do not simulate passive queue fills in V1.
- [ ] Record one-leg-only fills as exposed positions, reserve capital, and mark potential loss; do not treat the other leg as synthetically filled.
- [ ] Update cash, positions, realized/unrealized PnL, resolution payout, and bankroll conversion metadata transactionally.
- [ ] Add tests for full/partial/no fill, depth walk, latency price move, fee arithmetic, one-leg exposure, expiry, resolution, and restart-safe fill idempotency.

### Task 10: Recording orchestration and continuous operation

**Files:** Create record service, task supervision, health state, logging setup, and CLI wiring.

**Interfaces:** `RecordService.run(config) -> None`; service owns discovery, subscriptions, persistence, strategy/risk/execution pipeline, and graceful cancellation. Health snapshot reports feed synchronization and last event timestamps.

- [ ] Run market and reference feeds concurrently with structured task cancellation; persist incoming raw events before strategy processing.
- [ ] Route normalized market events through book state, strategies, risk, paper execution, and ledger in a deterministic order.
- [ ] On process restart, recover open paper positions and run metadata, then synchronize snapshots before generating new intents.
- [ ] Add structured logs with run id, market id, event type, and reason codes; redact credentials and avoid per-tick noisy output by default.
- [ ] Expose health/heartbeat in logs and CLI status; stop new simulated entries when data freshness or feed sync fails.
- [ ] Wire `record` CLI, signal handling, graceful SQLite checkpoint, and configurable storage path.
- [ ] Add integration tests using local fixture streams for reconnect, persistence, restart, stale block, and graceful shutdown.

### Task 11: Replay and reproducible evaluation

**Files:** Create replay clock/runner, deterministic event ordering, run isolation, and replay tests.

**Interfaces:** `ReplayRunner.run(events, strategy, config, speed=0) -> StrategyRun`; speed 0 is instantaneous, positive speed preserves scaled inter-event delays.

- [ ] Read stored raw events in provider/receive-time order using a documented tie-break rule and reconstruct normalized events.
- [ ] Feed replay through the same strategy, risk, paper executor, and ledger interfaces used by record mode.
- [ ] Seed any stochastic stress model from run config; baseline execution remains deterministic.
- [ ] Support explicit time ranges and strategy/config versions; write a separate replay run without mutating source recording.
- [ ] Add tests asserting identical replay outputs from identical inputs/config and changed output when latency/fee/depth changes.

### Task 12: Metrics, reports, and no-go evidence

**Files:** Create metrics aggregation, CLI report output, and fixture-based metric tests.

**Interfaces:** `build_report(run_id) -> RunReport`; report includes counts, gross/net PnL, fees, depth slippage, fills, partials, drawdown, exposure, opportunity lifetime, and assumptions.

- [ ] Aggregate seen/executable opportunities, net edge distribution, fills, partial-fill rate, failed attempts, holding time, capital utilization, and PnL.
- [ ] Mark outcomes to the latest valid book and realize payouts only on confirmed resolution; distinguish marked and realized PnL.
- [ ] Report fees, depth cost, latency effect, unresolved/one-leg exposure, and rejected intents by reason.
- [ ] Label sample size and date range prominently; suppress or caveat Sharpe where sample frequency/length is insufficient.
- [ ] Add sensitivity reports across configured latency and adverse execution assumptions; never select the best case silently.
- [ ] Add tests for hand-calculated report fixtures, empty runs, unresolved positions, EUR conversion assumptions, and insufficient sample caveats.

### Task 13: Server packaging and operator guide

**Files:** Create optional `Dockerfile`, operational section in `README.md`, sample service configuration, and deployment checklist.

- [ ] Build a non-root single-process runtime image with persistent data volume and environment-based configuration.
- [ ] Document local installation and `record`, `replay`, `report` workflows, read-only credential setup, database backup/restore, restart behavior, and disk growth.
- [ ] Document health checks, log inspection, feed outage behavior, and how to stop a run safely.
- [ ] Confirm the server process can run without a secret for public market collection and reports the reference-feed limitation clearly.
- [ ] Document that deployment is paper-only and that live trading remains a separate design/review, not a runtime flag.

## Completion Gates

1. **Collector gate:** verified snapshots/deltas and reference feeds persist with auditable timestamps and can recover from reconnects.
2. **Replay gate:** the same recording and config produce deterministic metrics and fills.
3. **Paper gate:** fees, depth consumption, latency, partial fills, naked-leg risk, and portfolio PnL are visible in reports.
4. **Evidence gate:** held-out results cover multiple days/markets and remain positive after adverse execution assumptions without unacceptable drawdown; otherwise document no-go or extend collection.
5. **Server gate:** restart, persistent storage, health, backup, and graceful stop are documented and operational.

Passing these gates does not authorize live orders. Any later live phase needs a separate design and explicit approval after reviewing current venue access, market rules, fees, minimums, geography, tax, and security.

## Self-Review

- **Spec coverage:** collector, discovery, reference price/TWAP, raw log, replay, both strategies, fees, latency, partial fills, risk, reports, and server operations map to Tasks 1–13. Live execution, other venues, Solana, and LLM trade control are expressly excluded.
- **Placeholders:** no TBD/TODO steps; strategy thresholds and latency are explicit configuration values to be set and recorded, with no claim that defaults are profitable.
- **Interface consistency:** normalized `MarketEvent` feeds storage/replay/strategy; `OrderIntent` passes risk before `PaperExecutor`; `Fill` updates the transactional ledger; report consumes the persisted `StrategyRun` and ledger.
- **Review focus coverage:** each of the five listed failure modes has task-owned behavior and tests in Tasks 2–4, 6, 9–11.
- **Repository caveat:** the project directory has no Git metadata at plan creation, so the plan does not make commits a prerequisite; introduce version control before collaborative multi-branch work or deployment.
