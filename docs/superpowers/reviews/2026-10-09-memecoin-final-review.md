# Revisión final de la rama meme coins (9-oct-2026)

Revisión de toda la rama `feature/memecoin` por un revisor de contexto limpio (solo lectura) tras implementar las 11 tareas del plan. Este documento conserva los rulings y los menores diferidos; el ledger de ejecución era un directorio ignorado por git.

## Resultado

1 crítico, 3 importantes (tras reclasificar por efecto) y 7 menores. Crítico e importantes arreglados con test rojo primero; suite 678 verdes; `ruff` con los 3 avisos preexistentes.

- **Crítico:** las posiciones no vendibles ocupaban huecos de `max_open_positions` para siempre, congelaban la estrategia y hacían que una tasa de rug más alta pareciera costar menos en la tabla de sensibilidad. Ahora no cuentan; las filas de sensibilidad incluyen `stuck` y `rejections`.
- **Importante:** órdenes pendientes de un pool que no se vuelve a muestrear retenían hueco y cash; ahora caducan (`no_snapshot_after_latency`) pasado `due_at` + 2× el intervalo de muestreo más lento.
- **Importante:** una fila corrupta (JSON o fecha ilegible) abortaba todo el replay; ahora se salta, se cuenta (`ReplayResult.skipped`) y se avisa.
- **Importante (reclasificado):** el sesgo de cobertura de la recogida (pools que nacen finos y crecen no se vuelven a muestrear) ahora se declara en los supuestos de cada informe.

## Rulings

- Task 2: Ruling: plan's new files triggered ruff I001/DTZ001; fixed with ruff --fix and a targeted noqa on the intentional naive-datetime test — keeps the 3 pre-existing warnings only — cost if wrong: none
- Task 6: Ruling: test_thin_pool_rejects_the_buy... asserted exactly one rejected buy, but Scripted re-enters at the next snapshot so a second order is rejected at session end; assert the single slippage rejection instead — engine behavior is correct — cost if wrong: none
- Task 7: Ruling: the plan's replay test expected one round trip but new_pool_momentum re-entered the same pool after exiting; added an engine rule 'a pool is entered at most once per run (rejected entries may retry)' with two tests (RED→GREEN) in test_memecoin_engine.py — mirrors the Polymarket stacking fix; spec silent — cost if wrong: strategies that want re-entry need an explicit opt-in later
- Task 8: Ruling: committed with 4 ruff ISC004 warnings (my && chain did not gate on ruff); fixed in the next commit by parenthesizing the assumption strings — keeps only the 3 pre-existing warnings — cost if wrong: none. From Task 9 on, ruff is checked before the commit.
- Task 9: Live smoke (230 s, solana+base, 1 req/3 s): 245 snapshots, 98 distinct pools (solana 162/76, base 83/22), 0 malformed items, 3 HTTP 429 with retry-after 0 near the end, no errors, clean SIGINT exit. Ruling: added a 15 s minimum cooldown after a 429 (RATE_LIMIT_COOLDOWN_SECONDS) with a RED→GREEN test because retrying at the 3 s interval hit the limit again — not re-measured live after the change — cost if wrong: slightly slower recovery
- Task 11: Ruling: CLAUDE.md is untracked and absent from this worktree, so its update is done in the main checkout after the merge — cost if wrong: none. Deferred idea: report money strings carry up to 28 digits (e.g. -11.2301074773...); quantize for display.
- Final: Ruling: address-less items and malformed payloads are counted but not persisted (spec says stored as malformed; the plan's test pins counted-only) — kept as planned; cost if wrong: such items are invisible to replay
- Final: Ruling: no snapshot dedup by stable key (provider gives no timestamp; the 30 s cache plus the sampling floor already prevent duplicate samples) — cost if wrong: duplicate rows would inflate sample counts
- Final: Ruling: RandomEligible draws per eligible snapshot (design choice for the null baseline) — cost if wrong: the null enters ~67% of pools per hour at default sampling, which may be more aggressive than intended

## Menores diferidos

- cash can go slightly negative via the network fee on a zero-liquidity sell
- engine/strategy/report arithmetic runs under the ambient Decimal context (only the simulator pins 50 digits); report money strings have up to 28 digits — wrap in localcontext(CONTEXT) and quantize for display
- `memecoin report` accepts a run from a Polymarket replay DB in the same data dir
- report/sensitivity use the current config, not the run's stored settings fingerprint
- order_usd == bankroll_usd passes validation but every entry is rejected insufficient_cash (need includes the network fee)
- calibration_pairs raises KeyError on a noul answer without 'probability'
- session-end rejections use executed_at=due_at, which can add a UTC day to the days caveat
