# Relevo de implementación — 8 de octubre de 2026

## Objetivo vigente

Construir un recolector continuo de datos de Polymarket y un simulador de paper trading. Debe medir si existe una ventaja ejecutable después de comisiones, profundidad, latencia y fills parciales. No debe enviar órdenes reales ni contener claves privadas, signing ni endpoints de trading real.

El objetivo no es prometer rentabilidad con 50–100 €. Las dos carteras iniciales de 50 € y 100 € son escenarios paper. Si los resultados no sobreviven a condiciones adversas, el resultado correcto es no-go o seguir recogiendo datos.

## Documentos que mandan

1. [Especificación de diseño](superpowers/specs/2026-10-08-paper-market-engine-design.md).
2. [Plan de implementación](superpowers/plans/2026-10-08-paper-market-engine.md).
3. [Ledger de ejecución](../.superpowers/sdd/2026-10-08-paper-market-engine/progress.md). Está ignorado por Git, pero existe localmente y conserva revisiones y decisiones de ejecución.
4. [PROMP.md](../PROMP.md), petición amplia original y restricciones.

Si hay contradicción, aplica primero la petición humana actual, después la especificación y por último el plan.

Documento adicional de revisión: [revisión de calidad de Task 10](superpowers/reviews/2026-10-08-task-10-quality-review.md) con los 2 bloqueantes y 7 importantes pendientes, evidencia de sondas y el orden de corrección.

## ESTADO ACTUAL — LEER PRIMERO (8 de octubre de 2026)

- **Meme coins: giro a consolidadas y piloto BigQuery (10-oct-2026, sin código en `src/`).** El usuario decidió evitar monedas recién nacidas e ir a medianas/grandes; presupuesto paper de 0,2 SOL por sesión como capital (no como ticket), con stop loss/take profit/corte del día. BigQuery público de Solana verificado (esquema, actualidad, reconstrucción de reservas en PumpSwap con error < 0,3 %; ~52 GB de 1 TB gastados; `Token Transfers` e `Instructions` no sirven para reservas, solo `Transactions`, caro: ~146 GB/día). Primer backtest exploratorio sobre 15 pools consolidados con OHLCV gratis: sin ventaja frente al azar, neto ≈ coste (ver `docs/research/memecoin-data-sources-spike-2026-10-10.md`). Borrador de fase exploratoria (sin aprobar): `docs/research/memecoin-exploratory-phase-DRAFT-2026-10-10.md`. `memecoin-go-no-go.md` intacto. Siguiente: decidir si estudiar seguimiento de carteras grandes (necesita lista de carteras) o ampliar el universo.
- **Spike de fuentes de datos Solana (10-oct-2026, sin código en `src/`):** el colector sufre 429 constantes de GeckoTerminal (206 de 238 líneas de log) y deja ~3 snapshots por pool de Solana; además re-muestrea pools ya muertos. Sondeo 1 hecho: el OHLCV por pool de GeckoTerminal (gratis) rellena precio/volumen pero no liquidez, y `/trades` se limita a 300. **Pendiente: sondeo 2** (BigQuery público de Solana u otra fuente gratuita on-chain para reservas/trades históricos; no verificado). Detalle, cautelas y pasos siguientes en `docs/research/memecoin-data-sources-spike-2026-10-10.md`. No se cambió el colector ni los criterios go/no-go; no hay commit de este trabajo.
- **Meme coins V1 (paper) implementada el 9-oct-2026** (rama `feature/memecoin`, plan `docs/superpowers/plans/2026-10-09-memecoin-research-env.md`): paquete `src/prediction_engine/memecoin/` (recolector GeckoTerminal, simulador AMM de producto constante, motor con latencia/cash/rugs, estrategias `new_pool_momentum`/`random_eligible` (línea nula)/`no_trade`, replay, informe con cola de pérdidas y sensibilidad a la tasa de rug, comandos `memecoin collect|replay|report|compare`), migración v7 (`meme_snapshots`, `meme_trades`, `meme_judgments`) y, para la V2, etiquetas + tabla de juicios + `analysis/calibration`. Comprobación en vivo (230 s, solana+base): 245 snapshots, 98 pools distintos, 0 items mal formados, 3 respuestas 429 con `retry-after: 0` (ahora hay enfriamiento mínimo de 15 s; no re-medido). Reglas añadidas durante la ejecución: un pool se entra como máximo una vez por run. **No verificado:** fidelidad de la aproximación de reservas, la tasa de rug real, comportamiento durante varios días, y el efecto del enfriamiento tras 429. Ninguna cifra de PnL es evidencia: la muestra es de minutos.
- **Recolector de meme coins en marcha desde el 9-oct-2026** (fusionado en `main`; PID en `logs/memecoin-collect.pid`, log en `logs/memecoin-collect.log`, datos en `data/memecoin.db`; instrucciones de comprobación y parada en `CLAUDE.md`). `main` subido a GitHub el 9-oct-2026 con confirmación del usuario.
- **Memecoins: revisión final y viabilidad (9-oct-2026).** Revisión de rama aplicada (crítico: posiciones no vendibles congelaban huecos e invertían la sensibilidad a rugs; importantes: órdenes huérfanas, filas corruptas, sesgo de cobertura declarado): ver `docs/superpowers/reviews/2026-10-09-memecoin-final-review.md` (rulings y 7 menores diferidos). Investigación externa de viabilidad en `docs/research/memecoin-viability-2026-10-09.md` (evidencia: entorno dominado por rugs/MEV, sin edge probado para minoristas; GeckoTerminal puede exigir borrar la caché a las 24 h: confirmar antes de publicar datos) y criterios go/no-go fijados antes de mirar datos en `docs/research/memecoin-go-no-go.md` (500+ entradas, 4+ semanas, mejor que `random_eligible` con IC bootstrap que excluya 0, robusto a `rug_rate` 0,10 y 0,30). Siguiente paso: dejar `memecoin collect` corriendo semanas y evaluar con esos criterios; el resultado esperable y válido es no-go.
- **Estado 9-oct-2026 (cierre de sesión):** ramas realism/bench/discovery fusionadas; suite 534 verdes. Re-revisión de Task 10 hecha y sus hallazgos importantes aplicados (liquidación por token ganador porque `market_resolved` trae el condition id; pares no financiables se rechazan enteros; marcas al cierre solo con libros sincronizados; el reporte valora la parte cubierta a coste; aviso si el replay empieza sin snapshot/connect). **Sin verificar en vivo:** el formato del mensaje de suscripción dinámica de Polymarket, y la consulta de redescubrimiento (pagina todos los mercados abiertos cada 60 s). Polymarket rechazaba la conexión desde la red del usuario (bloqueo regional probable): no hay datos grabados aún. Pendiente: `docker build`, menores del review (query de `status`, citar valores de log, etc.).
- **Banco de investigación (9-oct-2026):** registro de estrategias (`strategies/registry.py`; integradas + `strategies_user/` + `--strategy-module ruta.py:Clase`), `prediction-engine strategies`, `replay --strategy NAME` (una estrategia aislada), `compare` (`analysis/compare.py`, sin elegir mejor) y plantilla `strategies_user/_template.py`. Flujo en `docs/research/README.md`. El código de usuario se ejecuta localmente con tus privilegios, sin sandbox. `service.py` no se tocó.
- **Realismo del paper (9-oct-2026, rama `agent/realism`)**: (1) **Apilado**: el servicio recuerda por run la cantidad ya tomada en cada nivel (token, lado, precio) y muestra a estrategias, riesgo y executor solo la profundidad restante (`tamaño - tomado - reservado por intents pendientes`); un nivel se repone con un snapshot nuevo del token o con un delta que AUMENTA su tamaño (un delta que mantiene o baja el tamaño no repone; un nivel eliminado olvida lo tomado). `complete_set` ya no apila sets sobre un libro que sigue cruzando. Se mantiene `test_distinct_pair_is_allowed_after_previous_pair_completes`. (2) **Latencia fiel (record y replay, mismo código)**: con `latency_ms == 0` el intent se ejecuta al instante sobre el libro de la decisión; con `latency_ms > 0` se APLAZA a `decision_at + latency` y se ejecuta en el primer evento de mercado con `received_timestamp >=` ese instante, contra el libro justo ANTES de aplicar ese evento (= el libro en el instante de ejecución). El movimiento del libro durante la latencia cambia los fills. Los intents pendientes cuentan en exposición y cash del snapshot de riesgo (sets completos netados), reservan profundidad, y el pair gate se registra al aprobar. Al terminar la sesión (fin de feed, parada, fallo, fin de replay) los intents aún pendientes NO se ejecutan: quedan con fila de intent y decisión `allowed` con `blocked_by = session_ended_before_execution` (un resume no los recupera). Gate nuevo `pending_execution` para un intent id repetido en la ventana. Los tests de `test_service.py` usan ahora `latency_ms=0` (reloj real: un intent aplazado nunca vería un evento posterior); la latencia se cubre en `tests/test_realism.py` con tiempos controlados. Suite: 508 verdes. **Límite:** el reabastecimiento por "delta que aumenta" es optimista (repone todo el nivel, no solo el incremento); la profundidad consumida no se descuenta de bids usados solo para marcar posiciones.
- **Task 11 (replay) implementada el 9-oct-2026** (`src/prediction_engine/replay/`, `prediction-engine replay`): reutiliza `RecordService` en una sesión offline (`begin_offline_session`/`ingest`/`end_offline_session`), orden por `received_timestamp` + id de inserción (market antes que referencia en empate), escribe `DATA_DIR/<run-id>.db` y abre el origen en solo lectura (`Database.open_readonly`). Test de equivalencia: grabar con `RecordService` y reproducir da los mismos fills y decisiones. Suite: 488 verdes. **(Límite superado el 9-oct-2026: ver «Realismo del paper»; la latencia ya usa el libro de `decision+latency`.)** Siguiente: Task 12 (métricas/reporte) y Task 13.
- **Task 12 (reporte) implementada el 9-oct-2026** (`src/prediction_engine/analysis/reports.py`, `prediction-engine report`): `build_report(db, run_id)` separa PnL realizado de valor marcado, cuenta rechazos por razón y gates, exposición/one-leg, parciales, fees, distribución de net edge, y emite caveats de muestra (<30 fills, <3 días, <10 mercados) sin calcular Sharpe. `build_sensitivity` re-reproduce el rango con varias latencias y las lista sin elegir la mejor. **No registrado (no se informa):** slippage por fill y vida de la oportunidad. Suite: 499 verdes. Pendiente: Task 13 (servidor) y re-revisión acotada de Task 10 (la política de apilado ya está hecha).
- **Task 13 (servidor) escrita el 9-oct-2026**: `Dockerfile` (no-root, volumen `/data`, `record` por defecto), `.dockerignore` y guía de operador en el README (parada, resume, health, backup, disco, checklist). **No verificado:** el daemon de Docker no estaba activo, así que la imagen no se construyó; solo se comprobó que el wheel se construye. Prueba `docker build` antes de fiarte.
- **Rama `main`, sin push.** Task 10 (arreglos de calidad, fase GREEN) implementada el 9 de octubre de 2026 sobre la fase RED existente.
- **Tasks 1–10: implementadas.** Pendiente solo la re-revisión acotada de Task 10 contra su [documento de revisión](superpowers/reviews/2026-10-08-task-10-quality-review.md). Siguiente: Task 11 (replay), Task 12 (métricas/reporte go/no-go), Task 13 (servidor).
- **Suite: `python3 -m pytest -q` → 488 pasan, 0 fallan** (476 tras Task 10 + 12 de Task 11). `ruff` → los 3 avisos preexistentes (`config.py` I001; `database.py` I001+UP037); no añadir ninguno.
- **Cómo se resolvió cada hallazgo:**
  - **B1**: `WebsocketsTransport` convierte `WebSocketException` en `WebsocketsProtocolError(ConnectionError)` (connect/send/recv) → los bucles de reconexión de ambos feeds lo capturan. El heartbeat de mercado también tolera `ConnectionError`. Un escape del feed de referencia fija `_reference_failure` (el feed pasa a no disponible con razón y se registra el detalle).
  - **B2**: nuevo `RiskReason.INSUFFICIENT_CASH` y `PortfolioSnapshot.available_cash_eur` (gate en `_sizing`, solo compras, permitido en el límite exacto). Si el ledger aun así lanza "insufficient paper cash", `_handle_intent` lo persiste como decisión rechazada y la run sigue viva. **No se añadió un gate de "un set por mercado"** (contradice `test_distinct_pair_is_allowed_after_previous_pair_completes`): ver pregunta abierta abajo.
  - **I1**: `_supervise` cancela y espera a las hijas en un `finally`. **I3**: `LedgerRepository.reopen_run` en resume. **I5**: migración **v6** (`risk_decisions.blocked_by`) y `RiskDecision.blocked_by` (`pair_in_flight`, `existing_fills`); la decisión sigue `allowed=1`. **I6**: `run()` cierra con `aclose()` los transportes inyectados en todas las salidas.
  - **I2**: los ids de oportunidad de `complete_set` y `momentum` ya no incluyen el reloj (derivados del contenido), así que `has_fills` reconoce el mismo evento tras un resume/replay. No protege frente a eventos nuevos (ver pregunta abierta).
  - **I4**: `_portfolio_snapshot` marca el exceso desnudo de cada posición al mejor bid (se persiste con `mark_position` si cambia); la parte cubierta de un set completo se valora a coste (su edge solo se realiza al resolver). Los circuit breakers ya ven pérdidas no realizadas.
- **Pregunta abierta RESUELTA (9-oct-2026):** política de profundidad consumida por nivel (ver «Realismo del paper»); el apilado queda acotado por la profundidad visible restante.
- **Menores no hechos**: ver la sección Menores del documento de revisión (query de `status`, warning con cero mercados, citar valores de log, etc.).
- **Aviso de infraestructura:** el despacho de subagentes con prompts largos falló antes con `Bad Request: {"model":"big-pickle"}`.

### Resumen de la revisión de calidad de Task 10 (ver el documento completo)

Bloqueantes: **B1** las excepciones reales de websockets no encajan en el vocabulario de reconexión de los feeds → desconexiones rutinarias matan la sesión (y el feed de referencia queda "disponible" con historia congelada); **B2** `ValueError` no capturado al agotarse el cash paper mata la run (`stop_reason="ValueError"`) y deja el resume bloqueado para siempre. Importantes: **I1** `_supervise` filtra tareas hijas al cancelarse (escrituras a BD cerrada); **I2** `has_fills` vacío porque los intent ids dependen del reloj; **I3** la run reanudada conserva `status`/`ended_at` viejos; **I4** `mark_price` nunca se escribe (circuit breakers ciegos a pérdidas no realizadas) y HANDOFF lo afirmaba falsamente; **I5** intents bloqueados por el pair gate quedan `allowed=1` sin fila de intent ni razón; **I6** `HttpxTransport.aclose` muerto (fuga de pool); **I7** sin tests de fallo/cancelación del supervisor, wiring CLI de `record` ni reloj inyectado. La fase RED commiteada ya fija el comportamiento esperado de todos ellos.

### ESTADO HISTÓRICO — Estado del repositorio al detener la Task 4 (obsoleto, se conserva por trazabilidad)

- Repositorio: `https://github.com/SitoSt/prediction-market-paper-engine.git`
- Último commit de producto en ese momento: `e41ed24 Add Polymarket public market feed`.
- Prueba completa en ese momento: `python3 -m pytest -q` → 59 tests aprobados.
- `ruff` tenía siete avisos anteriores en config/storage/tests; hoy son 3.

## Lo ya implementado y revisado

### Tarea 1 — base del proyecto y configuración

Commits: `955dd45`, `97ce54c`.

- Paquete Python 3.12+ en `src/prediction_engine`.
- Pydantic, httpx, websockets y pytest definidos en `pyproject.toml`.
- Configuración tipada, estricta, solo modo `paper`; valores por defecto para BTC, ETH, SOL, XRP, DOGE, HYPE, BNB y carteras paper de 50/100 EUR.
- `REFERENCE_FEED_API_KEY` se representa con `SecretStr` y no aparece en `repr` ni logs.
- CLI con `record`, `replay --from/--to --speed` y `report --run-id`; hasta implementar sus servicios devuelven un error claro.
- `.env.example`, `config/example.toml`, `.gitignore`, `data/.gitkeep`, README inicial.
- El TOML de ejemplo se carga realmente y `--speed` rechaza valores negativos.

Limitación: instalación editable no se probó por acceso a PyPI/permisos del entorno. Los comandos sí se ejercitaron con `PYTHONPATH=src`.

### Tarea 2 — dominio y libro de órdenes

Commits: `52b99fe`, `fc4151f`.

- Modelos estrictos para `Market`, `MarketEvent`, `BookSnapshot`, `BookDelta`, `BookState`, `Opportunity`, `OrderIntent`, `Fill`, `Position`, `FeeSchedule` y `StrategyRun`.
- Valores monetarios/cantidades usan `Decimal`; timestamps UTC y se rechazan timestamps naive.
- Un mercado binario requiere dos outcomes y dos identificadores distintos.
- Precios de outcomes binarios validan `[0, 1]`; tick size valida `(0, 1]`.
- `BookState` acepta snapshots, actualiza deltas, elimina niveles de tamaño cero, marca duplicados y exige resync ante gaps o token incorrecto.
- Los campos nuevos del proveedor no se mezclan con el modelo normalizado: quedan dentro de `MarketEvent.raw_payload`.

Decisión importante: la ausencia de fee se representa en el dominio; el bloqueo de oportunidades con comisión desconocida se debe implementar en Task 6 (riesgo) y Tasks 7–9 (estrategia/ejecución), no en estos tipos pasivos.

### Tarea 3 — SQLite, eventos y ledger paper

Commits: `794e203`, `b06c75a`, `c939c80`.

- SQLite con migraciones v1/v2, WAL, checkpoint y backup online.
- Tablas para runs, markets, raw events, snapshots/deltas, reference prices, opportunities, intents, fills, positions y metrics, con índices por mercado/tiempo, run/tiempo, tipo/tiempo y secuencia.
- `Decimal` se guarda como texto; el cálculo de ledger usa contexto explícito de 50 dígitos con `ROUND_HALF_EVEN` y no depende del contexto global del llamador.
- Raw events son append-only, conservan timestamp del proveedor y de recepción, y se reproducen con el orden: provider timestamp, sequence, receive timestamp, insertion id.
- Fills y posiciones son transaccionales e idempotentes por fill id.
- Eventos sin ID del proveedor usan una clave SHA-256 estable de source, tipo, timestamp proveedor, sequence, schema version y payload. **No incluye la hora de recepción**, por lo que un reintento recibido más tarde se deduplica. Dos eventos realmente distintos sin ID y con esos mismos campos se coalescen: limitación aceptada y documentada.

### Tarea 4 — adaptación de mercado público de Polymarket (pendiente de corrección)

Commit: `e41ed24`.

Se implementó `src/prediction_engine/venues/polymarket.py` con transportes HTTP/WebSocket inyectables y tests/fixtures locales:

- Descubrimiento mediante Gamma keyset público, paginado con `closed=false`, `limit` y `after_cursor`.
- Filtra mercados Up/Down de 5 minutos para los activos configurados.
- Mapea ids de outcome de CLOB V1 (token ids) y V2 (position ids) al identificador genérico del dominio.
- Public market stream: `book`, `price_change`, `last_trade_price`, `tick_size_change`, `new_market`, `market_resolved`.
- Envía `PING` de aplicación cada diez segundos y re-suscribe tras reconectar.
- Impide procesar deltas hasta obtener un snapshot `book` nuevo tras una reconexión.
- Desglosa price-change batches en deltas con contador de llegada local; este contador **no** es una secuencia del proveedor y no detecta pérdidas de red.
- Fee incompleta se representa con `UnknownFee`; no se presume cero.

La revisión independiente encontró tres fallos que deben corregirse antes de dar por aprobada la tarea 4:

1. `feeRateBps`/`fee_rate_bps` con el número entero `0` se trata falsamente como ausente por el patrón `a or b`. Debe diferenciar `None` de un cero conocido. Añadir pruebas para `0` y `"0"`, y mantener `UnknownFee` si falta.
2. Mensajes con tipo conocido pero estructura inválida se etiquetan como snapshots/deltas válidos. Ejemplo: `{"event_type":"price_change"}` puede superar la puerta de snapshot. Validar antes los campos y tipos obligatorios. Mensajes inválidos deben salir como `malformed`, conservar `raw_payload` y no abrir la puerta de snapshot.
3. Una trama WebSocket binaria UTF-8 inválida lanza `UnicodeDecodeError` fuera de la ruta controlada y mata el feed. Convertirla en evento `malformed` o activar reconexión controlada; añadir fixture de bytes inválidos.

La corrección se pidió al subagente `implement_task_4`, que fue interrumpido antes de cambiar archivos. Su prompt de corrección está registrado en el ledger.

### Tarea 6 — risk engine e intent gate

Cada comportamiento se hizo con TDD (test en rojo primero). Suite completa 283 tests verdes; ruff sin avisos nuevos.

Commit: `30e983c`; revisión de calidad aplicada en `8a619c8`.

- `prediction_engine.risk`: `RiskEngine.evaluate(intent, market, book, portfolio, now) -> RiskDecision`, pura y determinista: recibe `now`, nunca llama al reloj; mismo estado + mismo input producen misma salida (`evaluate` solo muta estado vía `trip`). Los límites de configuración se convierten con `Decimal(str(valor))`, sin aritmética flotante para dinero. Toda la aritmética usa un contexto explícito de 50 dígitos (`RISK_DECIMAL_CONTEXT`, `ROUND_HALF_EVEN`) que ignora el contexto global del llamador.
- Orden de comprobación (gana el primer fallo): kill switch → pérdida diaria → drawdown → reglas/payout inválidos → mercado no abierto → fee desconocida (`UnknownFee`) → feed desconectado → libro no sincronizado → feed stale (edad de recepción; recibos fechados en el futuro también son `feed_stale`) → dato obsoleto (edad proveedor; libros con fecha futura son `data_age_exceeded`) → referencia requerida obsoleta (incluida fecha futura) → latencia → edge neto insuficiente → conversión de bankroll inválida → límite por orden → exposición por mercado → exposición agregada → libro cruzado (spread negativo) → spread excesivo → liquidez (`max(order quantity, min_book_depth)`) → slippage excesivo.
- Semántica de límites: tamaño, edge, spread, slippage, latencia y data-age permiten el valor exactamente en el límite y rechazan solo al superarlo; un libro cruzado (best ask por debajo de best bid, posible con deltas independientes) se rechaza siempre como `crossed_book`; pérdida diaria y drawdown disparan el circuito en `>=`. Kill switch: el primer `trip(reason)` gana y solo se limpia construyendo un motor nuevo para otra run; no hay des-trip a mitad de run. `trip` también lo abren el circuito por pérdida diaria o drawdown.
- Contratos de `PortfolioSnapshot` (los exige `evaluate`): `daily_loss_eur` es la pérdida paper del **día natural UTC actual** evaluada en `now`, y la ventana la define el llamador (el motor compara el valor y no recalcula calendario); `peak_equity_eur` es el máximo rodante desde el inicio de la run y **nunca se resetea a mitad de run** (el drawdown es `peak - equity`, clampado a cero); `total_exposure_eur` y `market_exposure_eur` MÁS los intents aprobados pero aún no llenos (exposición pendiente) los refresca el llamador entre evaluaciones — el motor no computa fills.
- `RiskReason` son códigos estables (`str, Enum`, 21 valores) que se persisten verbatim en `reason_code` para reportes: `daily_loss_exceeded`, `drawdown_exceeded`, `kill_switch_tripped`, `market_rules_invalid`, `market_not_open`, `unknown_fee`, `feed_disconnected`, `feed_unsynced`, `feed_stale`, `data_age_exceeded`, `reference_stale`, `invalid_bankroll_conversion`, `excessive_latency`, `insufficient_edge`, `per_order_limit_exceeded`, `per_market_limit_exceeded`, `aggregate_limit_exceeded`, `crossed_book`, `excessive_spread`, `insufficient_liquidity`, `excessive_slippage`.
- El edge proviene de `intent.risk_constraints["net_edge"]` (ausente o no finito → `insufficient_edge`). La referencia se exige con `risk_constraints["requires_reference"] is True` y se alimenta con `engine.observe_reference(ReferencePrice)` (por `market.asset`); los intents que no la exigen operan sin dato de referencia. `minimum_net_edge` vive en `[strategy]` y `[risk]`: **el de `[risk]` es el gate autoritativo**; el de `[strategy]` solo criba candidatos en la capa de estrategia.
- Persistencia: migración de esquema **v3** con tabla `risk_decisions` (run_id, intent_id, market_id, allowed, reason_code, tripped_by, evaluated_at, detail, decision_json), índices por run+evaluated_at, reason_code e intent_id. Se eligió una tabla dedicada a decisiones en vez de reusar `intents`/`metrics` porque una intención rechazada no debe contaminar el ledger, y las decisiones son registro de auditoría que el rejugado de `intents` no debe reproducir. `RiskDecisionRepository.record` es un INSERT simple (no idempotente) y `list_decisions` devuelve decisiones fiables con códigos estable; el motivo del rechazo queda fuera del ledger. **Task 10 debe llamar a `RiskDecisionRepository.record()` para CADA decisión (aprobada y rechazada) antes de devolverla al llamador**; la idempotencia/re-jugado de `record` y la factoría de `BookObservation` desde el estado de libro son responsabilidad de Tasks 10/12.
- Config saneada: `latency_ms` es ahora un kwarg obligatorio del motor (se alimenta desde `[app] latency_ms`, sin default duplicado en el motor); `min_book_depth` (default 0, ge=0) exige `depth >= max(quantity, min_book_depth)`; se valida `max_market_exposure_eur <= max_aggregate_exposure_eur`; `now` debe ser tz-aware (ValueError claro si no); el resolver de fees es inyectable (`fee_resolver`, default `FeeAdapter().schedule`).
- Referencia implementada con tres chequeos en secuencia para stale/no-sincronizado y feed, reglas inválidas/mercado no abierto y fee desconocida como parte de `evaluate` (no solo de discovery), tal y como pedía el handoff. Límites de riesgo nuevos en config: `max_aggregate_exposure_eur`, `max_drawdown_eur`, `minimum_net_edge`, `max_spread`, `max_slippage`, `min_book_depth`.

### Tarea 7 — interfaz de estrategia y detector de complete-set

Cada comportamiento se hizo con TDD (test en rojo primero: `ModuleNotFoundError: prediction_engine.strategies` en la colección completa). Suite completa 318 tests verdes (283 previos + 35 nuevos); ruff sin avisos nuevos sobre los archivos tocados (los 7 avisos anteriores en config/storage/tests siguen intactos).

Commit: `Add complete-set strategy detector`.

- `prediction_engine.strategies`: protocolo `Strategy` (nombre, versión, `config_identity`, `on_event(event, context) -> Sequence[OrderIntent]`) y `StrategyContext` (run_id, now UTC, mercado y libros por token; el validador exige que los libros cubran exactamente los dos tokens del mercado con token/market coherentes). `config_fingerprint` hashea la configuración serializada (SHA-256, claves ordenadas) y `new_strategy_run` abre cada `StrategyRun` con `strategy`, `strategy_version` y `metrics["config_identity"]`, de modo que ninguna run queda sin identidad de versión/config.
- `CompleteSetDetector` (calculadora pura, sin reloj): camina AMBAS escaleras de asks al mismo `q`, con `q = min(candidato, profundidad_yes, profundidad_no)` (la escalera más fina manda), bajo contexto decimal explícito de 50 dígitos. `net_edge(q) = q * 1 − cost_yes − cost_no − fees − execution_reserve − risk_reserve`; fees por nivel con la fórmula publicada `shares * rate * p * (1 − p)` vía `venues.polymarket.taker_fee`, con la tasa SOLO del `FeeSchedule` versionado del mercado (sin tasa global; `UnknownFee` bloquea la oportunidad). Reservas configuradas por par completo (quote por YES+NO) y multiplicadas por `q`. Candidatos de tamaño: `step, 2*step, … <= max_size`, filtrados por `market.minimum_size`; se elige el candidato con mayor `(net_edge, q)`. Rechaza: mercado no abierto, reglas en blanco, libros desconectados/no sincronizados/ausentes/stale/futuros, asks vacíos, profundidad por debajo del mínimo, net edge no positivo y net edge bajo el mínimo configurado (copia `[strategy]` como criba; el de `[risk]` sigue siendo el gate autoritativo).
- Componentes preservados en `Opportunity.costs`, con claves por nombre de outcome (`cost_up`/`fees_down`, etc.; ver revisión abajo): coste por pata, `gross_cost`, fees por pata, `fees`, `execution_reserve`, `risk_reserve`. `opportunity_id` determinista (SHA-256 de mercado|evento causal|now|q) y `causal_event_id` con fallback estable si el evento no trae id.
- `CompleteSetStrategy`: emite intents COMPRADOS pareados atados a la oportunidad (`intent_id = opportunity_id:token_id`, `risk_constraints` con `net_edge`, `opportunity_id`, `pair_id`, estrategia y versión); ambas patas o ninguna; límite de cada pior peor ask caminado; `expires_at` desde config. La pareja NUNCA se marca completa aquí: la completitud la confirman los fills de ambas patas en Task 9. Bandeja `pop_opportunities()` para que Task 10 persista vía `OpportunityRepository`. Solo actúa en `book_snapshot`/`book_delta` y si `complete_set_enabled`.
- `taker_fee(quantity, price, schedule)` vive en `venues/polymarket.py` junto a `FeeAdapter`: el venue es dueño de su fórmula de fees, sin tasa codificada; el texto `formula`/versión del schedule es metadata de auditoría, no input del cálculo (el texto ahora coincide con la fórmula publicada `shares * rate * p * (1-p)`; la revisión de Task 7 lo corrigió).
- Config nueva en `[strategy]` (con validación step<=max y claves añadidas al filtro de `load_config` y a `config/example.toml`): `complete_set_max_size` (5), `complete_set_size_step` (1), `complete_set_execution_reserve` (0.005/par), `complete_set_risk_reserve` (0.01/par), `complete_set_max_book_age_seconds` (5), `complete_set_intent_ttl_seconds` (30). Los defaults son marcadores de paper, no umbrales probados.
- Tests (35): sin edge (asks suman >= 1 y gross negativo), gross positivo/neto negativo por reservas, componentes completos del Opportunity, fees a tasas distintas por mercado (0.02 vs 0.20), fee desconocida, profundidades desiguales (q = escalera fina), profundidad bajo el mínimo del mercado, caminado multi-nivel con límite por pata, libro stale/futuro/no sincronizado/desconectado/sin snapshot/asks vacíos, mercado cerrado/reglas en blanco, frontera del mínimo (en el límite emite, por debajo no, edge cero nunca), intents pareados con vinculación y expiración, sin pata suelta, bandeja, id causal con fallback, candidatos topados por max y filtrados por mínimo, protocolo/isinstance, identidad de config y run, determinismo (mismos inputs = mismos resultados e ids), estrategia desactivada, eventos no-libro, validación de contexto y config, y carga de `config/example.toml`.

#### Revisión de calidad de Task 7 (commits `Scope strategy ids to runs in storage` y `Fix complete-set leg labels`)

Suite completa 328 tests verdes (318 + 10 nuevos, rojo primero); ruff de vuelta a la línea base de 7 avisos preexistentes.

- **Ids de estrategia con alcance por run en storage (migración v4)**: los PK globales de `opportunities`, `intents` y `fills` pasan a compuestos `(run_id, id)`. El `opportunity_id`/`intent_id` determinista es intencionadamente idéntico entre runs — Task 11 (replay) re-juega bajo un run nuevo y NO debe chocar con la run original; la idempotencia se mantiene DENTRO de cada run (`ON CONFLICT(run_id, …) DO NOTHING`; `record_fill` chequea dup `(fill_id, run_id)`). `fills` mantiene FK `(run_id, intent_id) → intents(run_id, intent_id)`. Un fill cuyo intent existe en OTRA run falla ahora con `unknown intent for run {run_id}: …` (la rama "belongs to another run" se eliminó: en ESTA run, ese intent es desconocido). La migración v4 reconstruye las tres tablas en una transacción con `PRAGMA foreign_keys = OFF` (receta oficial de SQLite; `defer_foreign_keys` no sirve porque el DROP implícito de la tabla padre deja violaciones en la cola hasta commit). `risk_decisions` queda como estaba: `decision_id` autoincrement, no único, sin id de run.
- **Etiquetas de coste por nombre de outcome**: `Opportunity.costs` usa `cost_{label}`/`fees_{label}` con label = outcome en minúsculas y no-alnum → `_` (`cost_up`/`fees_down` en Up/Down; en mercados Yes/No sigue saliendo `cost_yes`/`fees_no`). Claves neutras sin cambio (`gross_cost`, `fees`, `execution_reserve`, `risk_reserve`). Grep confirmó cero consumidores de las claves viejas — sin migración de datos.
- **Fórmula del fee schedule**: `_fee_schedule` escribe `shares * rate * p * (1-p)`, ya coincidente con la fórmula publicada y `taker_fee`; se eliminó la tensión documentada arriba (el cálculo nunca leyó el texto).
- **Fallback causal**: sin `event_id`, el fallback añade `local_arrival_counter` cuando existe en `raw_payload` (`{source}:{type}:{iso}:{counter}`) para desambiguar eventos simultáneos; payloads sin contador conservan el id anterior (tests y determinismo intactos).
- **`PAYOUT_PER_PAIR = 1`** documentado como propiedad estructural del mercado binario, no configurable.
- Tests nuevos (10): ids escopados por run, idempotencia dentro del run, fill cross-run, intent desconocido para el run, migración v3→v4 con downgrade inline y prueba de PK compuestos, replay round-trip (run-B re-juega mismos outputs con posiciones/cost-basis propios), etiquetas Up/Down, contador causal, borde de edad de libro y fees cero.

**Diferido (no hacer sin decisión explícita):**
- Códigos de motivo de rechazo en la estrategia (Task 12): `on_event` descarta en silencio; si Task 12 quiere reportar causas, decidir si crece un canal de diagnóstico o se emiten registros de rechazo — diseño pendiente.
- Re-emisión (Tasks 9–10): con ids por run, reemitir la misma oportunidad es legítimo; la pareja solo debe emitirse si no hay patas en vuelo y la profundidad acumulada re-caminada justifica un par nuevo (no reemitir por cada delta con la misma firma).
- Task 8: decidir si `StrategyContext` gana campo `reference` opcional o la estrategia recibe un provider de histórico inyectado; no tocar el contrato hasta decidir.
- El outbox (`pop_opportunities()`) lo drena Task 10; Task 7 solo lo alimenta.

### Tarea 8 — benchmark de momentum (experimental, nunca “arbitraje”)

TDD rojo primero (`ModuleNotFoundError: prediction_engine.strategies.momentum` en la colección de `tests/test_strategies.py`, mismo patrón que Task 7). Suite completa 361 tests verdes (328 previos + 33 nuevos); ruff de vuelta a la línea base de 7 avisos preexistentes. Verificación por mutación: cambiar el borde de umbral y quitar el filtro causal hace fallar 12 tests acotados; revertido vuelve a verde.

Commit: `Add momentum benchmark strategy`.

- **Decisión de contexto (opción a)**: `StrategyContext` gana `reference: list[ReferencePrice] | None = None`. Se prefiere a inyectar un provider porque el contexto es el contrato de evaluación ya construido por Task 10 y los precios de referencia normalizados ya se persisten (`reference_prices`, Task 3): Task 10 puede reconstruir la lista causal desde la base sin un nuevo tipo. Campo con default → los constructores existentes siguen válidos pese a `extra="forbid"`. El filtro causal (provider y recepción `<= now`) vive en la estrategia, no en el contenedor.
- **Semántica de señal fijada**: la ventana usa SOLO `value_kind == "spot"` (los `twap` se ignoran para no mezclar tipos; `MomentumConfig` no expone `reference_kind`). Cambio = último spot vivo versus el último spot con `provider_timestamp <= now - window_seconds`, en bps. Se admiten AMBAS direcciones: `change_bps >= threshold_bps` compra el outcome `Up`; `change_bps <= -threshold_bps` compra `Down`. El umbral exacto cuenta como cruzado (convención at-limit de Tasks 6/7). El mercado debe estar `open`, con `asset` y con par de outcomes `Up`/`Down` (match case-insensitive exacto; un mercado Yes/No no tiene outcome correspondiente → sin señal).
- **Frescura**: `max_price_age_ms` acota la edad (provider y recepción) tanto del spot actual como de los libros (mismo patrón `_usable_snapshot` de Task 7); en el límite exacto se acepta. Datos de referencia ausentes/vacíos, de otro símbolo, solo TWAP, stale o fechados en el futuro → “sin señal”, nunca excepción. `now` es siempre el instante de evaluación; no hay reloj de pared en la estrategia.
- **Delay (máquina de estados por mercado)**: la primera evaluación que cruza registra `crossing_at = now`; la entrada se desbloquea en la primera evaluación con `now >= crossing_at + delay_ms`, señal aún vigente y best ask objetivo `<= max_entry_price` (en el límite se acepta). Máximo un intent por cruce; una reversión de la señal cancela el cruce pendiente y re-armar empieza un delay nuevo. El libro/`cap` no borran el estado: solo bloquean la emisión.
- **Reproducibilidad**: `Opportunity` gana campos opcionales con default (`strategy_version: str | None`, `signal: dict[str, str]`), porque `costs` es solo dinero (`NonNegativeDecimal`) y no admite timestamps ni bps negativos. `signal` lleva en texto decimal/ISO: `reference_kind`, `window_seconds`, `window_start_price`, `window_end_price`, `change_bps`, `threshold_bps`, `direction`, `crossing_timestamp`. Storage serializa el modelo completo (`opportunity_json`) y revalida; los registros anteriores siguen válidos por los defaults. `opportunity_id` determinista SHA-256 (`momentum-…`), sin run_id (replay de Task 11 lo replica).
- **Riesgo**: el intent lleva `requires_reference=True` (Task 6 sí lo lee) y `net_edge=Decimal(0)` — el benchmark no computa edge. Con `[risk] minimum_net_edge` por defecto (0.02) TODOS los intents de momentum se rechazan en el gate autoritativo: es deliberado y conservador. Para ejecutar el benchmark hay que bajar el mínimo de `[risk]` de forma explícita (decisión humana, umbrales validados con datos), no un default.
- **Calibración vs holdout (contrato para Task 12)**: `threshold_bps` (y el resto de `momentum_*`) entra en `config_identity` (fingerprint de todo `StrategySettings`), así que distintos conjuntos de umbrales son runs/identidades distintas. El reporte de Task 12 DEBE partir calibración y evaluación en intervalos separados y versionar el conjunto de umbrales; Task 8 no implementa el flujo de replay. `MomentumConfig(window_seconds, threshold_bps, delay_ms, max_price_age_ms, max_entry_price)` es la interfaz de señal fijada por el plan; el TTL de intents vive aparte (`momentum_intent_ttl_seconds`).
- Config nueva de `[strategy]` (defaults marcadores, NO probados): `momentum_delay_ms` (0), `momentum_max_price_age_ms` (5000), `momentum_max_entry_price` (0.99), `momentum_intent_ttl_seconds` (30); se suman al filtro de `load_config` y a `config/example.toml`. `momentum_window_seconds` (60) y `momentum_threshold_bps` (25) ya existían.
- Tests nuevos (33): borde exacto de umbral arriba/abajo (en el límite emite, por debajo no), historial insuficiente, referencia ausente/vacía/otro símbolo/solo TWAP, stale y borde exacto de edad, precio futuro ignorado (no look-ahead), libro stale/desconectado/no sincronizado/futuro, delay respetado y cancelado al revertir, tope de precio de entrada en el momento de entrada (borde exacto y por encima), un intent por cruce, mercado cerrado/Yes-No/sin asset, campos de señal+versión en la oportunidad, constraints de riesgo (`requires_reference`, `net_edge`), determinismo de oportunidades e ids, protocolo/isinstance, `MomentumConfig` valida su interfaz, contexto acepta `reference`, estrategia desactivada, eventos no-libro, outbox y carga de las claves en `config/example.toml`.

**Diferido (Task 8):**
- Códigos de motivo de rechazo en la estrategia (Task 12) y re-emisión siguen pendientes igual que en Task 7; momentum emite a lo sumo un intent por cruce.
- `_causal_event_id` está duplicado de `complete_set` (se evitó tocar Task 7); deduplicar a `base.py` si Task 12 lo necesita.
- Los intents de momentum no llevan la señal en `risk_constraints` (solo la oportunidad la lleva); si el reporte de Task 12 quiere reconstruirla desde decisiones de riesgo, decidir si se duplica.

#### Revisión de calidad de Task 8 (commit `Harden momentum strategy state and signal guards`)

Suite completa 366 tests verdes (361 + 5 nuevos, rojo primero); ruff de vuelta a la línea base de 7 avisos preexistentes.

- **Podado de estado en mercados no válidos (revisión)**: `on_event` descartaba silenciosamente los eventos no-libro sin podar `_crossings`; ahora cualquier evento que reporte el mercado como intradable (cerrado, sin par Up/Down o sin asset) limpia su entrada ANTES del early-return. El guard usa `_tradable_market` (única fuente de verdad); `_evaluate` ya no repite el chequeo en su cabecera porque el guard lo garantiza. Test: cruce → cierre vía `market_resolved` (evento no-libro) → el estado pendiente desaparece y re-armar empieza un delay nuevo.
- **División por cero del baseline**: `change_bps = (end - start) / start` podía dividir por `start.price == 0` (solo alcanzable con entradas hostiles/bypassed, como el guard de non-finitos de Task 6); `_signal` ahora devuelve sin señal si `start.price <= 0` y el estado pendiente se limpia (consistente con cualquier fallo de frescura). Test con `ReferencePrice.model_construct` (price 0) → sin intent y sin excepción.
- **Baseline de ventana y snapshots**: se documenta y fija que el ancla del inicio de ventana es la última observación spot causal a/before `now - window_seconds`, y que un `is_snapshot=True` sirve igual como ancla (mismo valor normalizado, solo ingestión de warm-up). Test mezclando un snapshot como baseline.
- **`config/example.toml`**: comentario operativo claro: momentum reporta `net_edge = 0` y TODO intent lo bloquea el `minimum_net_edge` autoritativo de `[risk]` (0.02) hasta bajar ese gate tras calibración; `threshold_bps` debe ser > 0 (cero operaría ante cualquier tick). Placeholders no probados.
- **`threshold_bps` prohibe el 0**: `MomentumConfig.threshold_bps` y `StrategySettings.momentum_threshold_bps` pasan de `ge=0` a `gt=0` (cero = "operar ante cualquier tick", inconcebible para un benchmark; la interfaz del plan no requiere 0). Test de rechazo.
- **Memoria del cache de cruces acotada**: `_crossings` ahora respeta `MOMENTUM_MAX_CROSSING_STATES = 1024`, expulsando la entrada más antigua (orden de inserción FIFO) cuando se supera el tope; queda documentado en el docstring del módulo. Test: 1029 mercados distintos → `len(_crossings) <= 1024`, expulsados los 4 más antiguos.
- Fuera de alcance, como pidió la revisión: la deduplicación de `_causal_event_id` (sigue diferida) y la estructura del `opportunity_id` (sin run_id, determinista).



### Tarea 9 — paper executor y contabilidad de cartera

TDD rojo primero (`ModuleNotFoundError: prediction_engine.execution` en la colección; luego `ImportError: cannot import name 'PortfolioState'` en storage). Suite completa 410 tests verdes (366 previos + 44 nuevos: 30 del executor puro + 11 de storage + 3 de integración); ruff de vuelta a 5 avisos preexistentes (bajó de 7 porque se corrigieron de paso dos avisos en `tests/test_storage.py`).

Commit: `Add paper executor and portfolio accounting`.

- **Executor puro y determinista** (`prediction_engine.execution.PaperExecutor`): única interfaz `execute(intent, decision_time, book_at_execution, fee_schedule) -> ExecutionResult`. No tiene reloj: la latencia avanza `execution_at = decision_time + latency_ms`, y `decision_time` debe ser tz-aware y coincidir con `intent.decision_at` (si no, `ValueError`). `latency_ms` y `max_book_age_seconds` son kwargs obligatorios (sin defaults ocultos; el llamador los alimenta desde config; la fuente canónica de `max_book_age_seconds` es la clave `[paper] max_book_age_seconds` de `AppConfig`, recién añadida). `ExecutionResult` (con `ExecutionStatus`/`ExecutionReason`) valida invariantes: `filled + unfilled == requested`, `fills` presentes si y solo si `filled > 0`, `average_price`/`best`/`worst`/`depth_slippage` presentes si y solo si hay fills, `total_fee` cero sin fills, y coherencia status/reason (unfill exige reason, fill no lo admite). El resultado NO se persiste: Task 10 deriva el remanente de `intent − fills` y la tasa de parciales de `Fill.status`.
- **Selección y validez del libro en el instante de ejecución**: se re-expresa localmente la semántica de `_usable_snapshot` de Task 7 más los chequeos de feed del risk engine, evaluados en `execution_at` (la execution no importa la capa de estrategia ni el vocabulario `RiskReason`; reutiliza el tipo compartido `BookObservation`). Orden: conectado → sincronizado → snapshot presente → timestamps provider/recepción presentes → no futuros → edad `<= max_book_age_seconds` (en el límite se acepta). Libro stale/ausente/desconectado/no sincronizado → `ExecutionResult` REJECTED con reason estable y CERO fills; nunca un fill. Mercado/token del libro distintos al intent → `ValueError`.
- **Caminado de profundidad (V1)**: compras consumen asks visibles de menor a mayor hasta `min(intent.quantity, profundidad)` bajo el tope `limit_price`; ventas consumen bids de mayor a menor bajo `limit_price`. Sin fills pasivos de cola, sin re-cotización: el remanente se reporta (`unfilled_quantity`). Precio medio ponderado por cantidad; `depth_slippage` = distancia adversa entre el precio medio y el mejor nivel consumido (compra `avg − best`, venta `best − avg`), separada de cualquier reserva de riesgo. No liquidez → `NO_FILL` con reason `no_liquidity`.
- **Fees**: `taker_fee(qty, price, schedule)` reutilizada por nivel consumido (sin duplicar la fórmula ni codificar tasa global); `UnknownFee` o cualquier objeto que no sea `FeeSchedule` → REJECTED `unknown_fee` (nunca fee cero implícita). El schedule exacto se persiste por fill en el nuevo campo opcional `Fill.fee_schedule: dict[str, object] | None` (`schedule.model_dump(mode="json")`), junto con cantidad y precio ya presentes.
- **Caducidad**: `execution_at > expires_at` expira la intención COMPLETA con cero fills y reason `expired` (se evalúa antes de los guards y del libro); `execution_at == expires_at` sigue vigente (convención at-limit de Tasks 6/7/8). Un fill parcial antes de expirar deja el remanente como `unfilled_quantity`; no se rellena pasivamente.
- **Guards en memoria** (estado por proceso): una sola tentativa CONSUMIDA por `intent_id` (FILLED/PARTIAL/NO_FILL consumen; REJECTED/EXPIRED no, de modo que un reintento con libro fresco tras un rechazo por stale sí procede) y máximo una pareja viva por `opportunity_id` (un intent con `pair_id` distinto mientras la tentativa previa no ha expirado → REJECTED `pair_in_flight`). La segunda pata de la MISMA pareja sí se permite. La política de reemisión en sí queda para Tasks 7/8/10. El estado de tentativas no sobrevive a un reinicio: reejecutar la MISMA ejecución (mismo `intent_id` y mismo caminado de libro) es seguro porque los fill ids son deterministas (`f"{intent_id}:{index}"`) y el ledger los deduplica. La seguridad NO es incondicional: si tras un reinicio el libro cambió, el caminado produce fills nuevos y el ledger los acepta como fills distintos (doble conteo). Contrato para Task 10: antes de ejecutar un intent, saltarlo si ya existen fills para ese `intent_id` (o persistir las tentativas en BD). El guard "máximo una pareja viva por `opportunity_id`" está inerte en la práctica: complete-set fija `pair_id == opportunity_id` (una pata distinta de la misma pareja nunca llega a bloquearse) y momentum no lleva `pair_id`; Task 10 no debe confiar en él como control. Los `_attempts` caducados se podan en cada `execute` (`expires_at < execution_at`), así que su tamaño queda acotado por las intenciones vivas.
- **Contabilidad de cartera (migración v5)**: nueva tabla `portfolio` (`run_id` PK, `cash`, `reserved`, `eur_per_quote`, `conversion_at`, `updated_at`) y columnas nuevas en `positions` (`exposed INTEGER NOT NULL DEFAULT 0`, `potential_loss TEXT NOT NULL DEFAULT '0'`, `mark_price TEXT`, `marked_at TEXT`). `SCHEMA_VERSION = 5`. Nada de floats: toda la aritmética corre bajo `LEDGER_DECIMAL_CONTEXT` (50 dígitos, `ROUND_HALF_EVEN`). Magnitudes nativas del venue (quote/USDC); la conversión EUR es metadata explícita (`set_conversion`) que no reescribe precios ni posiciones.
- **`record_fill` extendido y transaccional**: tras el chequeo de idempotencia y el de intent conocido (se preserva la precedencia del error `unknown intent for run …`), exige un `portfolio` abierto (si no, `ValueError no open portfolio for run …`). Compra: debita `quantity*price + fee` de cash y falla con rollback si el cash es insuficiente. Venta: acredita `quantity*price − fee` y realiza PnL; la regla previa "sell fill exceeds open paper position" se conserva. Posición upsert (el `ON CONFLICT` no toca las columnas de mark), y `portfolio.reserved` se recalcula en la MISMA transacción como `SUM(potential_loss)` sobre posiciones `exposed=1` (solo el exceso desnudo, no el coste completo de cada fila).
- **Exposición derivada de cantidades (neteo de patas)**: tras cada fill, `_recompute_market_exposure` recalcula TODAS las filas del mercado con independencia de la estrategia que abrió cada pata. Para cada token, `excess = max(0, quantity − quantity_de_la_pata_hermana)`; `exposed = excess > 0` y `potential_loss = cost_basis_de_la_fila * excess` (una sola base de coste media por fila). Así una pareja completa (cantidades iguales) queda plana, una pata desigual expone solo el exceso, una segunda pata más pequeña no limpia la exposición de la pata mayor, y una fila cerrada (cantidad `0.0`) NO actúa como cobertura fantasma. La exposición de momentum (sin pareja) permanece abierta como capital en riesgo. Nunca se sintetiza la otra pata ni se cuenta como arbitraje completado.
- **Resolución e idempotencia**: `resolve_market(run_id, market_id, winning_token_id, resolved_at)` falla con `ValueError unknown market for run …` si no hay NINGUNA fila de posición para el mercado (mercado desconocido); con filas presentes, liquida cada posición abierta con payout estructural `PAYOUT_PER_SHARE = 1` (el ganador cobra cantidad, el perdedor cero: resolver con el token no poseído paga 0 y realiza `−cost_basis*quantity`), `realized_pnl += payout − cost_basis*quantity`, acredita el payout a cash y cierra la posición (cantidad 0, exposición limpia) en una transacción; reejecutarla devuelve `0` y es no-op (las posiciones cerradas no llevan cantidad). `mark_position` rechaza con `ValueError` un `mark_price` fuera de `[0, 1]`, `set_conversion` rechaza un `eur_per_quote` negativo, y `Position.unrealized_pnl` = `(mark_price − cost_basis)*quantity`.
- **Tests nuevos (57)**. Executor (30): fill total/parcial/nulo, caminado multi-nivel y tope de precio, caminado de venta, timestamp de latencia, precio desde el libro de ejecución (no de decisión), rechazo por libro stale en ejecución, aceptación en la edad máxima exacta, aritmética de fee / tasa cero / `UnknownFee` (con persistencia del schedule), caducidad pasada/en el límite/parcial con remanente, rechazos de validez del libro (ausente/sin timestamp/desconectado/no sincronizado/futuro) y reintento tras rechazo, `ValueError` de tz/decision mismatch/mercado/token, guards de pareja (duplicado, pareja en vuelo, segunda pata permitida, reemisión tras expirar), contrato del resultado (ValidationError) y determinismo. Storage (11): fill exige portfolio, apertura idempotente, débito de cash + reserva de capital expuesto, cash insuficiente con rollback, venta acredita y realiza PnL, completar la pareja limpia la exposición de ambas patas, resolución paga al ganador y cierra, resolución idempotente, mark + `unrealized_pnl`, conversión EUR, y migración v4→v5 con downgrade inline. Integración (3): pata suelta expuesta y nunca completada sintéticamente, rejuego idempotente tras "reinicio" con executor nuevo, y round-trip del schedule de fees por el ledger.
- **Fuera de alcance / handoff**: `ExecutionResult` no se persiste (Task 10 lo reconstruye del intent y los fills); la decisión de reemisión concreta vive en Tasks 7/8/10; `LoadRun` no incorpora aún el `PortfolioState` (Task 10 puede añadirlo si lo necesita). Los tests existentes de storage se actualizaron para abrir portfolio antes de registrar fills, y sus expectativas de versión de esquema pasaron de 4 a 5.

**Diferido (Task 9):**
- `resolve_market` no borra ni reinicia `mark_price`/`unrealized_pnl`; la posición queda cerrada con su último mark como dato histórico.
- Compartir un helper `_usable_snapshot` entre ejecución y estrategia (y su test de paridad) → Task 12.
- Contrato de la fuente de exposición para Task 10: `reserved` = solo el exceso desnudo vía `potential_loss`; documentar si el orquestador quiere además el coste completo por pata.
- Fijar la fuente del mark price (libro mid vs. último trade) → Task 10/12.

#### Revisión de calidad de Task 9 (commit `Fix pair exposure accounting and ledger edge cases`)

Suite completa 423 tests verdes (410 + 13 nuevos de la revisión, rojo primero); ruff de vuelta a los 5 avisos preexistentes.

- **Critical — la exposición se derivaba de la EXISTENCIA de una pata hermana, no de las cantidades** (`_exposure` limpiaba toda la exposición del mercado si encontraba cualquier fila hermana con `quantity != '0'`). Reescalado a neteo por cantidades (`_recompute_market_exposure`): `excess = max(0, quantity − hermana)`, `exposed = excess > 0`, `potential_loss = cost_basis * excess`; se recalcula el mercado entero tras cada fill, sin depender de `pair_id`. `reserved` pasa a `SUM(potential_loss) WHERE exposed=1` (antes `SUM(cost_basis*quantity)`, que sobrecontaba filas mayores que su exceso). Tests: patas desiguales (YES 3@0.4 + NO 4@0.5 → solo NO expuesta, reserva 0.5), complete-set dentro de una posición mayor (momentum YES 5@0.3 + NO 2@0.5 → YES expuesta con reserva 0.9), y segunda pata más pequeña (NO 4@0.5 + YES 2@0.4 → reserva 1.0).
- **Important — reinicio + libro divergente duplicaba fills** (nuevos índices → fills fantasma). Solo documentación/contrato (el código es de Task 10): se acota la afirmación de seguridad de reinicio a "mismo caminado de libro" y se fija el contrato de Task 10 "saltar un intent si ya existen fills para ese `intent_id`".
- **Important — comparación de cadenas `quantity != '0'`** (una venta total almacena `'0.0'`, que `!= '0'`): la reescritura de exposición elimina el filtro SQL y `resolve_market` ahora filtra `Decimal(quantity) == 0` en Python bajo `LEDGER_DECIMAL_CONTEXT`. Test: cierre total (`quantity` → `'0.0'`) y recompra desnuda → exposición contada correctamente.
- **Important — resolución del lado perdedor sin test**: nuevo test con el token no poseído como ganador → payout 0, cash intacto, `realized = −coste`, y re-resolución idempotente devuelve 0.
- **Minor — precio en el tope exacto**: dos asserts fijan que un nivel exactamente en `limit_price` sí se llena (compra `<=`, venta `>=`).
- **Minor — fuente canónica de `max_book_age_seconds`**: clave dedicada `[paper] max_book_age_seconds` → `AppConfig.max_book_age_seconds` (default 5), en `config.py`, `config/example.toml` y `tests/test_config.py`; se elimina la ambigüedad "p. ej. `[risk] max_data_age_seconds`".
- **Minor — crecimiento sin cota de `_attempts`**: se podan las tentativas con `expires_at < execution_at` en cada `execute`; test vía `consumed_intent_ids`.
- **Minor — validación en escritura del ledger**: `mark_position` rechaza `mark_price` fuera de `[0, 1]` y `set_conversion` rechaza `eur_per_quote` negativo (`ValueError`); tests.
- **Minor — mercado desconocido en `resolve_market`**: `ValueError` si no hay ninguna fila de posición; re-resolver un mercado ya resuelto sigue siendo idempotente-0; ambos testeados.
- **Minor — `unfilled_quantity` de un resultado rechazado es por tentativa**, NO el remanente (el remanente es `intent − fills` persistidos); documentado aquí.
- **Minor — guard de pareja inerte**: documentado para Task 10 (ver la viñeta de guards más arriba).
- **Minor — contexto hostil**: test que envuelve executor → ledger → resolución en `localcontext(prec=1)` y verifica valores exactos.

### Tarea 10 — orquestación de grabación y operación continua

TDD rojo primero (fallo de importación de `RecordService` en la colección; después los tests de integración fallan por comportamiento ausente). Commit base: `Add record service orchestration and CLI wiring`. Tras la revisión de calidad, commit `Harden record service contracts and tests`. Suite completa 452 tests verdes; ruff limpio en los ficheros tocados (quedan 3 avisos preexistentes en `config.py` y `storage/database.py`).

- **`RecordService` (orquestador)** en `prediction_engine.service`: descubre mercados (Gamma), lanza en paralelo el feed de mercado y el de referencia con supervisión de tareas cancelables, y enruta cada evento por un pipeline de consumidor único y determinista. Todo evento entrante del proveedor se persiste en el log crudo ANTES de cualquier estado derivado; un fallo de estrategia o ejecución nunca pierde la grabación (se registra `strategy_failed` y se continúa). Feeds y reloj se inyectan, de modo que los tests no tocan red ni reloj de pared.
- **Desviación de interfaz (documentada en el docstring)**: el plan pedía `run(config) -> None`; se implementó `await RecordService(config, market_ws_transport=…, discovery_transport=…, reference_ws_transport=…).run(resume_run_id=None, stop_event=None) -> str`. La config queda fija en el constructor y `run` recibe solo las entradas por sesión (objetivo de resume y stop), devolviendo el `run_id`. La CLI conecta `stop_event` a SIGINT/SIGTERM.
- **Dedup de eventos crudos**: `_process_market_event` honra el retorno de `events.append` (identidad de `event_dedupe_key`: `{source, event_id}` si el proveedor da un id estable, si no la huella de campos estables). Un duplicado no se re-enruta (`event_duplicate_ignored`). **CORRECCIÓN (revisión de calidad Task 10): la afirmación de que "aun así se vacían los outboxes en un `finally`" es FALSA para el caso duplicado** — el early-return ocurre ANTES del `try/finally` que drena (`service.py:391-395`). Arreglar drenando antes del early-return; ver el documento de revisión (Menores).
- **Puerta de pareja (pair gate)**: antes de ejecutar un intent con `pair_id`, si ya existe una pareja viva para `opportunity_id`/`pair_id` en el mismo mercado y no ha expirado, se bloquea (`pair_in_flight_blocked`). La segunda pata de la misma pareja sí pasa; una pareja distinta o una vez completada la anterior también.
- **Resync en resume**: `record --resume RUN_ID` reabre el portfolio (idempotente) y arranca el feed en estado no sincronizado; las estrategias no pueden emitir intents ejecutables hasta que llegue un snapshot fresco del token (`feed_unsynced` bloquea), y el portfolio no se re-siembra ni se resetea.
- **Exposición para el risk engine: SOLO desnuda** (decisión de la revisión). `_portfolio_snapshot` usa `position.exposed` y `position.potential_loss` del ledger, no el nocional bruto por pata. Una pareja complete-set totalmente cubierta consume CERO exposición, de modo que los límites por mercado/agregados no penalizan una posición sin riesgo direccional. `reserved` agregado = `SUM(potential_loss)`.
- **Sin "pending intents"**: como la ejecución es síncrona, un intent aprobado se llena (y sus fills se persisten) antes de cualquier evaluación posterior del mismo evento, así que su exposición ya es visible vía posiciones abiertas. No hay ventana observable de "aprobado sin llenar" y no se mantiene un registro pendiente separado; si la ejecución pasara a ser diferida, habría que reintroducirlo.
- **Límite de reinicio (documentado con aviso)**: los anclajes en memoria del risk engine (pérdida diaria, pico de equity, kill switch) se re-inicializan al arrancar un proceso nuevo, de modo que reiniciar a mitad de día RE-ANCLA los límites al equity actual y puede eludir un trip. Se fija con test el comportamiento actual (no persistido) para que un cambio futuro sea deliberado.
- **Health/heartbeat y CLI**: `health()` reporta `run_id`, `market_connected`, `synchronized_tokens`, `last_market_event_at`, `open_positions` y estado/reason del feed de referencia; un fin NORMAL del feed (o cualquier fallo) se reporta como `market_connected=False` y limpia los tokens sincronizados (`finally`). El heartbeat se emite a baja cadencia con `event=heartbeat`. La CLI gana `status` (solo lectura): `--config/--data-dir/--run-id`, imprime JSON con run/status/stop_reason/timestamps/conteos, y degrada a `no paper database at …` / `no paper runs recorded` / `unknown run: …`. Los secretos de CLOB nunca aparecen en logs (test explícito).
- **Contabilidad**: el pipeline es persistencia-primero por evento y el orden es append raw → estado book/reference → evaluación de estrategia → risk (evalúa y registra CADA decisión) → pair gate → skip si ya hay fills para el intent → registrar intent → ejecutar → registrar fill → vaciar outboxes. `run_id = f"run-{started:%Y%m%dT%H%M%S}-{uuid4().hex[:8]}"`; `StrategyRun(strategy="paper-record", strategy_version="1")`; paridad EUR `EUR_PER_QUOTE_PARITY = Decimal(1)`.

**Diferido (Task 10):**
- `replay` y `report` siguen siendo stubs de la CLI; se implementan en Tasks 11–12.
- Guardar/persistir los anclajes de riesgo para sobrevivir a un reinicio a mitad de día → decisión de Task 12 (métricas/no-go) o posterior.
- El mark price de posición toma el libro mid/último snapshot disponible; fijar su fuente canónica → Task 12. **CORRECCIÓN (revisión de calidad Task 10, I4): esta afirmación era FALSA hasta el 9-oct-2026; ahora el exceso desnudo se marca al mejor bid (ver ESTADO ACTUAL). Texto histórico:** — `mark_position` no tiene llamadores de producción y `_portfolio_snapshot` (`service.py:655`) siempre cae a `cost_basis`. Los circuit breakers de pérdida diaria/drawdown son hoy SOLO-REALIZADO; la pérdida desnuda no realizada NO mueve el equity. La fase RED ya exige marcarlo desde el libro; ver el documento de revisión.

#### Revisión de calidad de Task 10 (commit `Harden record service contracts and tests`)

Suite completa 452 tests verdes (441 previos + 11 nuevos/reescritos, rojo primero); ruff limpio en los ficheros tocados, 3 avisos preexistentes.

- **Important — exposición pendiente muerta ni testeada**: el mecanismo `_pending_intents` no tenía ventana observable (la ejecución es síncrona y los fills se persisten antes de cualquier evaluación posterior). Se ELIMINA y se documenta que el contrato observable es "una evaluación posterior ve la exposición ya comprometida vía el ledger". Tests: un intent posterior en el MISMO evento ve la exposición del intent anterior; y la nota de "reintroducir si la ejecución se difiere".
- **Important — falta de test de la puerta de pareja**: tests explícitos de que una pareja competidora del mismo mercado se bloquea y de que una pareja distinta se permite una vez completada la anterior.
- **Important — falta de test del gate de resync**: `test_resume_blocks_until_fresh_snapshot_then_allows` usa una estrategia guionada que emite un intent sin token en cada evento de libro: con snapshot (evento 0) → `feed_unsynced` y NO se registra; sin snapshot (evento 1) → permitido y registrado. Códigos de razón `["feed_unsynced", None]`.
- **Important — semántica de exposición (desnuda vs. bruta)**: se fija en SOLO desnuda (`potential_loss`), con comentario junto al snapshot y este HANDOFF; test que demuestra que una pareja completamente cubierta consume cero y que un intent nuevo no se bloquea por el límite por mercado que sí lo bloquearía con nocional bruto.
- **Important — reinicio re-ancla límites de riesgo**: documentado con aviso + test que fija el re-anclaje actual de pérdida diaria y drawdown tras reiniciar.
- **Minor 6 — CLI `status`**: nuevo subcomando de solo lectura (ver arriba) + tests de parser, base de datos ausente y resumen de la última corrida.
- **Minor 7 — desviación de interfaz**: documentada en el docstring de `RecordService` y aquí.
- **Minor 8 — dedup ignorado**: `events.append` ahora se honra; un evento crudo duplicado (mismo id estable) no se re-enruta. Test: dos eventos con el mismo `hash` producen UN solo snapshot.
- **Minor 9 — outboxes no vaciados**: se vacían SIEMPRE en un `finally` de `_process_market_event`, también para eventos sin mercado conocido. **CORRECCIÓN (revisión de calidad Task 10): "SIEMPRE" es FALSO para eventos duplicados** — el early-return de duplicado ocurre antes del `finally` (`service.py:391-395`). Ver el documento de revisión (Menores). (No hay cambio de semántica: la estrategia solo se invoca para eventos con mercado conocido.)
- **Minor 10 — health decía conectado tras el fin del feed**: `_run_market_feed` marca `market_connected=False` y limpia los tokens sincronizados en un `finally`; test tras el fin normal del feed.

#### Revisión de calidad de Task 10 — NO lista para fusionar (commit base `9d79864`)

Documento completo y evidencia de sondas: [revisión de calidad de Task 10](superpowers/reviews/2026-10-08-task-10-quality-review.md). Suite en el momento de la revisión: 452 verdes ×3. La fase RED de los arreglos ya está commiteada; **la implementación (fase GREEN) está pendiente**.

- **B1 (bloqueante) — vocabulario de excepciones de websockets**: `transports.py:56-58`/`:43-44` dejan pasar `ConnectionClosedError`/`InvalidMessage`/… que NO heredan de `OSError`/`ConnectionError`/`TimeoutError`; los bucles de reconexión de ambos feeds no las capturan → un cierre 1011 del proveedor finaliza la run como `failed` en vez de reconectar. En el feed de referencia, la excepción escapada termina `_run_reference_feed` permanentemente y deja `reference_available=True` con historia congelada. FIX: mapear en `WebsocketsTransport` (o ampliar las tuplas) y poner disponibilidad `False` con razón ante cualquier escape.
- **B2 (bloqueante) — cash paper agotado mata la run**: `_handle_intent` (`service.py:563-568`) no captura el `ValueError` que lanza `record_fill` (`repositories.py:411`); la tarea `market-feed` lanza y la run acaba `failed`, `stop_reason="ValueError"`. Causa raíz: complete-set re-dispara en cada libro que cruza y las parejas hedged cuentan exposición cero, así que solo el cash acota. El resume queda bloqueado (ids de intent dependientes del reloj). FIX: tratar el cash insuficiente como rechazo financiero persistido (`INSUFFICIENT_CASH`), añadir chequeo de cash en `_sizing` y/o suprimir re-entrada de complete-set con set hedged ya abierto.
- **I1** — `_supervise` (`service.py:290-296`) filtra hijas al cancelarse a sí mismo → `sqlite3.ProgrammingError: Cannot operate on a closed database`; FIX `try/finally` con cancel+gather.
- **I2** — `has_fills` (`service.py:560-562`) vacío porque los intent ids embeben reloj; FIX preferido: ids deterministas; si no, guard por posición/clase.
- **I3** — resume no actualiza `runs`; FIX `reopen_run` → `status='running'`, `ended_at`/`stop_reason` NULL (migración v6 + `LedgerRepository.reopen_run` ya fijados por la fase RED).
- **I4** — `mark_price` nunca escrito; circuit breakers solo-realizado; HANDOFF `:233` corregido arriba.
- **I5** — pair gate registra `allowed=1` sin fila de intent ni razón; FIX persistir `blocked_by` (migración v6, ya en RED).
- **I6** — `HttpxTransport.aclose` muerto; FIX cerrar transports en `_finalize` en todas las salidas.
- **I7** — faltan tests de fallo/cancelación del supervisor, wiring CLI `record` y reloj inyectado (todos ya en RED).
- **Seguridad y determinismo: PASARON.** No hay ruta de credenciales a logs/persistencia; el pipeline es orden total síncrono.

## Fuentes y hechos de API actuales ya confirmados

Documentación oficial consultada el 8 de octubre de 2026:

- [Discover Markets](https://docs.polymarket.com/market-data/discover-markets): datos públicos; Gamma `https://gamma-api.polymarket.com/markets/keyset?closed=false&limit=20`, páginas por `after_cursor`.
- [Real-Time Data](https://docs.polymarket.com/market-data/realtime-data): stream público de mercado en `wss://ws-subscriptions-clob.polymarket.com/ws/market`; subscription `{ "assets_ids": [...], "type": "market" }`; enviar `PING` textual cada 10s y esperar `PONG`.
- El stream estándar expone `book`, `price_change`, `last_trade_price`, `tick_size_change`. Con feature custom expone `best_bid_ask`, `new_market` y `market_resolved`.
- `book` trae bids/asks, asset id, condition id y opcionalmente timestamp/tick/min order. `price_change` contiene una lista de cambios con side, price y size. No se documenta una secuencia monotónica por cada delta; un contador local solo ordena recepción.
- El precio de referencia y TWAP se movieron a PolyBolt y requieren credenciales CLOB de lectura. URL actual: `wss://ws-live-v2.polymarket.com/ws`, autenticación con api key/secret/passphrase antes de suscribirse. Channels: `price.crypto` y `price.crypto.twap`, TWAP 60 segundos. Esto es Task 5; no mezclarlo con Task 4.
- Las comisiones deben extraerse por mercado. La fórmula publicada para determinados mercados crypto es `fee = shares × feeRate × p × (1-p)`, pero **no se debe codificar una tasa global**. Fuente: [Fees](https://docs.polymarket.com/trading/fees).

## Evidencia previa sobre estrategia

- Complete-set: en un mercado binario, YES+NO paga 1 al resolver; la condición es que el coste ejecutable de ambas patas, fees, slippage, latencia y riesgo de fill parcial sea menor que 1. No basta comprobar best asks.
- Investigación previa y datos históricos mostraron que un enfoque direccional simple sin señal de underlying perdió en los siete activos. Un pequeño experimento de momentum mostró resultados prometedores en muestras mínimas, pero no es evidencia suficiente ni razón para operar.
- Una muestra pública de BTC de un día con datos de libro/TWAP dio resultados muy sensibles al umbral: 7 operaciones con regla 0.10% fueron positivas, pero 32 con 0.05% perdieron. Conclusión: tasa de acierto no basta y no hay edge validado.
- Oraclebook y el estudio anterior alertan que complete-set aparente puede desaparecer por dinámica de fills. Por ello los Tasks 7–9 deben registrar ambas patas, ejecución parcial, exposición desnuda y markouts.

## Orden exacto para continuar

**AHORA (obligatorio antes de Tasks 11–13):** completar Task 10 ejecutando la fase GREEN de los arreglos de calidad.

1. Leer [la revisión de calidad de Task 10](superpowers/reviews/2026-10-08-task-10-quality-review.md) y correr `python3 -m pytest -q` para confirmar los 24 rojos de la fase RED ya commiteada.
2. Implementar, rojo→verde test a test, en el orden recomendado: **B1** (transports/reconexión), **B2** (cash no fatal + chequeo en `_sizing` + re-entrada de complete-set), **I1** (`try/finally` en `_supervise`), **I3** (`reopen_run`, migración v6 `blocked_by`), **I4** (mark price), **I5** (`blocked_by`), **I6** (cerrar transports), **I7** (tests faltantes), y los menores del documento.
3. Objetivo: `python3 -m pytest -q` → ≥476 verdes; `ruff` → 3 preexistentes; commitear en estilo del repo (p.ej. `Fix record service transport, cash, and resume robustness`); sin push.
4. Re-revisión acotada por un revisor independiente contra el documento; cerrar Task 10 solo sin hallazgos importantes.

**DESPUÉS, Tasks 11–13 según el plan:**

- Task 11: replay determinista. Gate de determinismo: mismos inputs → mismos ids/resultados; operar sobre rangos de fechas grabados sin mutar la run origen. Los ids deterministas que pide I2 alinean con esto.
- Task 12: métricas/reportes. Distinguir PnL realizado vs marcado, reason codes de rechazo de estrategia, split calibración/holdout (`threshold_bps` versionado), y persistir el mark price (I4).
- Task 13: empaquetado servidor/Docker/guía. Sin depender del push de los commits locales.

## Estado histórico — Orden de trabajo de las Tasks 4–9 (ya completadas, se conserva por trazabilidad)

1. ~~Retomar y terminar la corrección de Task 4.~~ COMPLETA.
2. ~~Task 5: adaptador de precio spot/TWAP de solo lectura.~~ COMPLETA.
3. ~~Task 6: risk engine.~~ COMPLETA.
4. ~~Task 7: complete-set detector.~~ COMPLETA. Fórmula conceptual:

   `net_edge(q) = q * payout_por_par - cost_yes(q) - cost_no(q) - fees(q) - execution_reserve(q) - risk_reserve(q)`.

5. ~~Task 8: benchmark de momentum.~~ COMPLETA.
6. ~~Task 9: paper executor.~~ COMPLETA.
7. Tasks 10–13: ver el orden vigente arriba.

## Reglas de implementación y revisión

- Usuario eligió subagentes y autorizó explícitamente trabajar en `main`, sin worktree.
- Un subagente implementa una tarea; otro revisa el diff. Corregir cualquier hallazgo Critical/Important y hacer re-revisión acotada. El flujo detallado está en el ledger ignorado.
- Cada comportamiento se hace con TDD: prueba primero, observar fallo esperado, implementación mínima, prueba focalizada y suite completa.
- No hacer push sin que el usuario lo pida explícitamente. El remoto ya existe y origin está configurado.
- No añadir ejecución real ni claves privadas. Las credenciales de CLOB para datos de referencia son opcionales, fuera de Git y nunca deben aparecer en reportes/logs.
- No usar floats para dinero, precio o tamaño. `Decimal` y UTC internos.
- No añadir tests o cambiar alcance fuera de lo que pide el plan salvo para corregir un defecto concreto encontrado por revisión.

## Comandos útiles

```bash
python3 -m pytest -q
python3 -m pytest -q tests/test_polymarket_feed.py
PYTHONPATH=src python3 -m prediction_engine --help
git status --short --branch
git log --oneline -10
```

## Decisiones que requieren revisión humana posterior

- Cualquier fase de trading real, firma, wallet, endpoint de órdenes o despliegue con dinero.
- Umbrales de edge/latencia/slippage que se vayan a usar para evaluar go/no-go: deben salir de datos recogidos, quedar versionados y ser conservadores.
- Uso o compra de archivos de datos de pago.
- Despliegue en el servidor 24/7 y exposición pública del servicio.
- El push de los ocho commits locales al repositorio remoto, si el usuario quiere conservar este estado allí.
