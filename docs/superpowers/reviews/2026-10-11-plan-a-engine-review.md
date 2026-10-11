# Plan A (motor v2): registro de ejecución y revisión, 11-oct-2026

Plan: `docs/superpowers/plans/2026-10-11-operator-v2-plan-a-engine.md`. Spec: `docs/superpowers/specs/2026-10-11-live-paper-operator-v2-design.md` (§4.3, 6, 7, 9) y `docs/research/council/2026-10-11-decision-record.md` (Enmienda 2, E5/E6). Ejecutado con subagentes (un implementador y un revisor por tarea, revisión final de toda la rama con el modelo más capaz), rama `feature/operator-v2-engine` fusionada en `main` por avance rápido (sin `push`). Resultado: 735 tests verdes (695 antes), `ruff` con los 3 avisos de siempre; `engine.py`, `simulator.py`, `strategy.py` y `replay.py` sin cambios de comportamiento.

## Qué se construyó
- `memecoin/plan.py`: `TradePlan` inmutable (stop, parcial, trailing, techo, tiempos) construido sobre el precio real de compra; reglas de salida puras `evaluate_plan` (orden: protección primero). Los niveles protectores llevan el nivel que no pueden mejorar.
- `memecoin/engine_v2.py`: `MemeEngineV2(settings, strategy, *, run_id, sol_usd, trades=None)`. Entradas con tamaño fijo en SOL, presupuesto de riesgo, reserva de caja, tope del 1 % de liquidez, tope de desvío de precio; salidas del plan (parcial, trailing, break-even, techo, 24/48 h); enfriamiento de reentrada; contabilidad en SOL (comisión de red, depósito de cuenta bloqueado y devuelto al cierre total); `equity_sol()`; parada del 20 % con liquidación; marcas de fin de sesión.
- `config.py` (`MemecoinSettings`): 19 ajustes nuevos (`plan_*`, `capital_sol`, `entry_size_sol`, `cash_reserve_sol`, `max_open_risk_fraction`, `price_gap_loss_fraction`, `max_size_liquidity_fraction`, `halt_drawdown`, `network_fee_sol`, `account_deposit_sol`, `operator_rug_rate`, `reentry_cooldown_seconds`, `entry_max_price_deviation`) con los valores de la Enmienda 2, documentados en `config/example.toml`.
- Tests: `tests/test_memecoin_plan_config.py`, `test_memecoin_plan.py`, `test_memecoin_engine_v2.py`.

## Decisiones (Rulings) tomadas durante la ejecución
Las del encabezado del plan (R0–R6) más las del ledger:
1. **R0** El motor v2 usa `operator_rug_rate = 0,02` (nuevo ajuste), no el `rug_rate = 0,10` de V1; si no, heredaba el valor viejo. Coste si es un error: un ajuste.
2. **Techo de las ventas protectoras con la comisión del pool:** neto ≤ cantidad × nivel × (1 − comisión). Un techo bruto salía ~0,5 % mejor de lo que da una venta real. Hallazgo del advisor, con test de comisión 0,005.
3. **R1** Riesgo de precio = 50 % de cada entrada en el presupuesto; el rug se sortea aparte (`is_unsellable` con `operator_rug_rate`).
4. **R2** Una posición `is_unsellable` vale cero en el equity desde su fill (para que la parada vea los rugs).
5. **R3** El SOL/USD llega inyectado (`sol_usd(snapshot)`); un valor no positivo usa el último válido; si no hay ninguno, la compra se rechaza (`no_sol_price`).
6. **R4** Las ventas pendientes no caducan en v2 (lo gestiona el operador, plan C); las compras pendientes sí caducan como en V1.
7. **R5** La estrategia solo decide entradas: se ignoran su `Enter.usd` y sus `Exit`.
8. **R6 / enfriamiento por pool, no por token** (el spec dice token): el plan B debe fijar un pool por token durante toda la ejecución o añadir una clave de token antes de evaluar.
9. **Desvío de precio unilateral:** solo se rechaza si el precio sube entre la decisión y el fill (uno más barato favorece al comprador); según el código del plan.
10. **Arreglo de ronda 1 de la tarea 5:** `equity_sol` valora todas las posiciones con un único SOL/USD actual (`_last_rate`) y sin efectos laterales (antes pisaba `_last_rate` con un valor viejo y mezclaba tipos de cambio).
11. Un commit (40b82a7) firma "Claude Haiku 4.5" en vez de la línea mandada: aceptado (es el modelo que lo escribió); además el tráiler de 40b82a7 y a499684 va pegado al asunto, sin línea en blanco. No se reescribió el historial.

## Resultado de la revisión final y avisos menores (ninguno bloquea; ver también `docs/ROADMAP.md`, "Pendientes técnicos")
- (a) `_observe_positions` no actualiza el pico mientras hay una salida pendiente: solo importa si la latencia supera el intervalo de muestreo (el efecto es pesimista); arreglo de una línea (llamar a `observe()` antes del salto por `exit_pending`).
- (b) Falta `assert engine._reserved == 0` tras los caminos de rechazo/caducidad (el invariante se comprobó con un script y se cumple).
- (c) `fee_usd` de una venta protectora con tope es la comisión sin tope; solo informativo. **El informe v2 (plan D) no debe reconstruir el bruto como `usd_amount + fee_usd`.**
- (d) El depósito de cuenta de una moneda "rugada" sigue contando en el equity (0,00149 SOL por rug): declararlo en el informe o darlo por perdido.
- (e) Enfriamiento por pool (ver R6).
- Además: el `price_usd` de las filas de venta en v2 es neto de comisión y con tope (el de V1 es bruto); el tope de liquidez solo se comprueba al decidir; las ventas pendientes y la liquidación de otros pools esperan al siguiente snapshot (plan C); faltan tests de límites exactos y de parada con latencia > 0; el test de determinismo con semilla 7 "rugea" ambos pools y no cubre parcial/stop/trailing (los cubren los tests de la tarea 4).
- Ledger completo de la ejecución: `.superpowers/sdd/2026-10-11-operator-v2-plan-a-engine/progress.md` (ignorado por git).
