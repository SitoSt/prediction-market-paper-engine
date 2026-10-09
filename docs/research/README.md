# Research workspace: from idea to evidence

Paper only. Nothing here sends orders, signs anything or uses keys. A strategy
is Python code you read; it emits bounded `OrderIntent` objects that still pass
through the risk gate and the paper executor. An LLM may help you write or
critique that code, but it never emits executable orders. "No edge" and "keep
collecting data" are valid verdicts. The built-ins (`complete_set`, `momentum`)
are **benchmarks, not proven strategies**.

## Workflow

1. **Idea.** Log it in [`ideas-log.md`](ideas-log.md) first: source, hypothesis,
   the data it needs, and the costs that could kill it. If the recorder does not
   capture the data it needs, stop there; the idea is not testable yet.
2. **Strategy.** Copy `strategies_user/_template.py` to `strategies_user/<idea>.py`,
   rename the class and `name`, and implement `on_event`. Rules: deterministic,
   no clock (use `context.now`), `Decimal` money, content-derived ids, and
   `risk_constraints["net_edge"]` after fees and reserves. Write a test first
   (see `tests/test_strategy_registry.py` for the pattern).
3. **Check registration.** `prediction-engine strategies` lists built-ins first,
   then everything in `strategies_user/` (files starting with `_` are skipped).
   Alternatively load one class explicitly: `--strategy-module path.py:ClassName`.
4. **Replay one strategy alone** so results are attributable:
   `prediction-engine replay --strategy my-idea --from 2026-10-01T00:00:00Z --to 2026-10-04T00:00:00Z`
   Without `--strategy`, replay keeps its old behavior (all built-ins together).
5. **Compare** the same range across strategies, in the order you list them:
   `prediction-engine compare --strategies complete_set,momentum,my-idea --from ... --to ...`
   The JSON shows fills, fees, realized and marked PnL, `rejected_by_reason` and
   caveats side by side. It never picks a best. Add `--output-dir DIR` to keep
   the per-strategy replay databases and run `prediction-engine report --run-id ... --data-dir DIR` on one.
6. **Read the caveats.** Small samples (under 30 fills, 3 days, 10 markets) support
   no conclusion. Known optimism: paper fills do not consume the book, so a
   persistent crossing book can stack repeated opportunities (see HANDOFF).
7. **Write the verdict** in the ideas log, including negative results.

## Calibration vs holdout

Tune parameters on one time range and judge on a LATER, untouched one.

- Pick ranges before looking at results, e.g. calibrate on days 1-3, hold out days 4-5.
- Never overlap them, and never go back to tune after seeing the holdout; if you
  do, that range is burned and you need new data.
- Report the holdout number as the result; the calibration number is only a
  fitting score. Count every variant you tried: many tries on one range will
  find a "winner" by chance.
- Use `report --sensitivity-latency-ms` on the holdout to check the idea
  survives realistic delay.

## Safety note

`strategies_user/*.py` and `--strategy-module` files are imported and executed
locally with your user's privileges, with no sandbox. Read any code you copy
from the internet before loading it. Do not paste secrets into strategies.
