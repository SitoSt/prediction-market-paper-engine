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
prediction-engine report --run-id RUN_ID   # not implemented yet
```

`replay` feeds the stored raw events and reference prices of the range (by receipt time) through the same strategy, risk, executor and ledger code as `record`, and writes the result to a separate `DATA_DIR/<run-id>.db`; the source `paper.db` is opened read-only. `--speed 0` is instantaneous, a positive value scales the recorded inter-event delays. `report` still exits with a not-implemented message.

## Paper assumptions

The default portfolios are independent paper scenarios of €50 and €100. Strategy thresholds in the example are conservative experimental placeholders, not recommendations. No strategy is proven profitable; all simulated fills and results require validation against realistic fees, liquidity, latency, and out-of-sample data.
