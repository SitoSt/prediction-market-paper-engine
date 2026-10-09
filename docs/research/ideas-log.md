# Ideas log

One entry per idea, newest first. Verdicts: `untested`, `no-edge`,
`inconclusive (need more data)`, `survives holdout (still paper only)`.
Nothing is called profitable here.

## Template

### <short title> (<date>)
- **Idea / source:** (link, tweet, paper, your own)
- **Hypothesis:** what mispricing or behavior, and why it should persist
- **Data needed:** fields/markets/horizon; is it already recorded?
- **Costs and frictions:** fees, spread, depth, latency, partial fills, capital lock-up
- **Strategy:** `strategies_user/<file>.py`, name, version
- **Calibration range / holdout range:** (disjoint, chosen before looking)
- **Result:** (compare/report numbers and caveats for the holdout range)
- **Verdict:**

## Benchmarks (built-in, not proven)

### complete_set
- **Idea / source:** built-in; buy YES and NO when both asks sum below the payout minus costs.
- **Hypothesis:** transient underround in binary markets exceeds fees and reserves.
- **Data needed:** both order books (recorded).
- **Costs and frictions:** market fee schedule, execution and risk reserves, depth. Known caveat: paper fills do not consume the book, so stacked sets make PnL optimistic.
- **Result:** none yet.
- **Verdict:** benchmark, not proven.

### momentum
- **Idea / source:** built-in; trade in the direction of recent reference-price movement.
- **Hypothesis:** reference-price drift leads the market's repricing.
- **Data needed:** reference prices (needs the optional reference feed).
- **Costs and frictions:** fees, delay, adverse selection. Thresholds are placeholders and must be calibrated on a range separate from the holdout.
- **Result:** none yet.
- **Verdict:** benchmark, not proven.
