# Prediction Engine

A Python 3.12+ paper-only collector and simulator for prediction market research. Version 1 records public data and evaluates simulated strategies; it has no live trading mode, order signing, or wallet integration.

## Install

```sh
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
```

Copy `config/example.toml` as a starting point for local settings. Optional read-only reference feed credentials can be supplied through environment variables listed in `.env.example`; credentials are not required for public market collection.

## Commands

```sh
prediction-engine record [--config FILE] [--data-dir DIR] [--resume RUN_ID]
prediction-engine status [--run-id RUN_ID]
prediction-engine replay --from 2026-01-01T00:00:00Z --to 2026-01-02T00:00:00Z [--speed 0] [--run-id ID]
prediction-engine report --run-id RUN_ID [--data-dir DIR] [--sensitivity-latency-ms 500,2000 --from T --to T]
```

`replay` feeds the stored raw events and reference prices of the range (by receipt time) through the same strategy, risk, executor and ledger code as `record`, and writes the result to a separate `DATA_DIR/<run-id>.db`; the source `paper.db` is opened read-only. `--speed 0` is instantaneous, a positive value scales the recorded inter-event delays. `report` prints a JSON run report (counts, realized vs marked PnL, fees, rejections by reason, exposure, assumptions and sample-size caveats) for a recorded or replayed run; with `--sensitivity-latency-ms` it also replays the range under each latency and lists every result without choosing a best case.

## Paper assumptions

The default portfolios are independent paper scenarios of €50 and €100. Strategy thresholds in the example are conservative experimental placeholders, not recommendations. No strategy is proven profitable; all simulated fills and results require validation against realistic fees, liquidity, latency, and out-of-sample data.

## Operating a recorder (paper only)

Deployment is paper-only. Live trading is a separate design and review, not a runtime flag; nothing here signs orders or holds keys.

### Run

```sh
docker build -t prediction-engine .
docker run -d --name recorder --restart unless-stopped -v engine-data:/data prediction-engine
# optional read-only reference feed (enables the momentum benchmark):
docker run -d --name recorder -v engine-data:/data --env-file .env prediction-engine
```

Without credentials the recorder still collects public books; the reference feed is disabled and `momentum` is switched off with a log line `event=reference_feed_disabled` / `strategy_disabled`. Locally: `prediction-engine record --data-dir data`.

### Stop, restart, resume

`docker stop recorder` (SIGTERM) or Ctrl-C asks the service to stop; it cancels its tasks, marks the run `stopped` and checkpoints the WAL. `kill -9` leaves the run as `running`: resume it with `prediction-engine record --resume RUN_ID` (the run returns to `running`, its ledger is kept, and it waits for a fresh book snapshot before trading). Find the run id with `prediction-engine status`.

### Health and logs

Logs are single-line `event=... key=value` records on stdout (`docker logs recorder`). `event=heartbeat` every 30 s carries `market_connected`, `synchronized_tokens`, `last_market_event_at`, `reference_available` and `open_positions`. A stale `last_market_event_at` or `market_connected=false` for more than a few minutes means a feed outage; websocket drops reconnect with backoff by themselves, and every outage is recorded as `connection_state` events. `prediction-engine status` summarizes the latest run read-only without touching the recorder.

### Feed outages

While a feed is disconnected or unsynchronized the risk gate rejects new intents (`feed_disconnected`, `feed_unsynced`, `feed_stale`); recording resumes after a fresh snapshot. A reference-feed failure only disables momentum.

### Backup and restore

All state is one SQLite file, `DATA_DIR/paper.db` (WAL mode). Take a consistent copy while it runs with SQLite's online backup, `sqlite3 data/paper.db ".backup backup.db"`, and restore by placing the copy at `DATA_DIR/paper.db` with the recorder stopped. Replay and sensitivity databases (`<run-id>.db`) are derived and can be regenerated.

### Disk growth

Raw events are append-only and dominate the size (every book snapshot and delta is stored twice: raw and normalized). Size scales with the number of active markets and the book update rate; measure a day of recording on your host before sizing the volume, and prune only by archiving whole databases, never by deleting rows from a recording you still want to replay.

### Deployment checklist

- [ ] Volume mounted at `/data`, backed up on a schedule.
- [ ] Restart policy set; process runs as the non-root `engine` user.
- [ ] Credentials (if any) only in the environment, never in the image, config file or database.
- [ ] Heartbeat visible in logs; alert if `last_market_event_at` stops advancing.
- [ ] Config file reviewed (`config/example.toml` values are experimental placeholders, not recommendations).
- [ ] Understand the report caveats before reading any PnL: small samples and `complete_set` stacking make paper results optimistic.

## Meme coin research (paper only)

Read-only recording of new pools from GeckoTerminal, a constant-product paper simulator with an explicit rug-rate assumption, and reports against a random-entry null baseline. See `docs/research/memecoin.md`.

```sh
prediction-engine memecoin collect --data-dir data
prediction-engine memecoin replay --strategy new_pool_momentum --from 2026-10-09T00:00:00Z --to 2026-10-10T00:00:00Z
prediction-engine memecoin report --run-id RUN_ID --rug-rates 0,0.1,0.3 --from ... --to ...
prediction-engine memecoin compare --strategies random_eligible,new_pool_momentum,no_trade --from ... --to ...
```
