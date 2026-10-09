# Meme coin research (paper, V1)

Read-only pool recording, deterministic paper simulation and reports for new meme coin pools. Nothing here holds keys, signs or sends transactions. A paper result is **not** evidence of live profitability.

## Workflow

```sh
prediction-engine memecoin collect --data-dir data              # record snapshots (Ctrl-C stops cleanly)
prediction-engine memecoin replay  --strategy new_pool_momentum --from T0 --to T1 --data-dir data
prediction-engine memecoin report  --run-id RUN --rug-rates 0,0.1,0.3 --from T0 --to T1 --data-dir data
prediction-engine memecoin compare --strategies random_eligible,new_pool_momentum,no_trade --from T0 --to T1
```

Times are ISO-8601 with a timezone. A replay writes `<run-id>.db` beside `memecoin.db` and never mutates the recording.

## How to read a result

- `random_eligible` is the **null baseline**: same eligibility, same exits, random entry. A strategy that does not beat it on a period it was not calibrated on has no demonstrated edge, only selection bias.
- Calibrate thresholds on one period and evaluate on a later, disjoint one chosen beforehand.
- Always read the loss tail (`worst_five`, `rug_like`) and the sensitivity to the rug rate before the mean.
- Reports carry sample caveats (< 30 positions, < 3 UTC days); no Sharpe is ever reported.

## Assumptions (also printed in every report)

- Constant-product pool; quote reserve = half the snapshot liquidity in USD; every order is quoted against its own snapshot.
- Latency: an order executes on the first later snapshot of the pool received at or after `decision + latency_seconds`.
- Costs: DEX fee, network fee per transaction, entry slippage tolerance; exits are never rejected for slippage.
- A pool is entered at most once per run (a rejected entry may retry).
- **Rug/honeypot rate is an assumption** (`rug_rate`, hash of seed and pool id), not a measurement. Fills ignore MEV, sandwiching and failed transactions.
- Exit rules use the snapshot spot price; sizes are USD.

## Provider limits (GeckoTerminal, measured 9-oct-2026)

The 4th rapid call returns 429 (with `retry-after: 0`, hence a 15 s cooldown), responses are cached for 30 s, and `pools/multi/{a,b,...}` returns up to 30 pools per call. The collector makes one request per cycle spaced by `request_interval_seconds`.

## Adding a strategy

Implement `MemeStrategy` (`name`, `version`, `on_snapshot(snapshot, positions) -> list[Enter | Exit]`) in `memecoin/strategies.py`, register it in `_FACTORIES`, add tests. Strategies are deterministic: no clock, no `random`; derive any draw from a hash.

## V2: model judgments

`meme_judgments` stores model answers (Noul probability, Choice distribution) computed in batch over recorded snapshots, with model, version and latency. `labels.label_pool` gives the after-the-fact outcome (forward return, rug) and `analysis/calibration` measures Brier, log loss and reliability. Plan: compare rules vs rules + judgment vs judgment gated by confidence on the same data and costs. A model never emits orders.
