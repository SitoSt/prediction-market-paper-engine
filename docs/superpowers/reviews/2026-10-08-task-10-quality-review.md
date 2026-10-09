# Revisión de calidad de Task 10 — orquestación de grabación

Fecha: 8 de octubre de 2026.
Alcance revisado: commits `fe4332e` (implementación) y `9d79864` (endurecimiento de contratos y tests) sobre base `63a85b0`.
Método: revisión senior de calidad (no de cumplimiento de spec, que ya había pasado), con sondas ejecutadas contra el código real.

## Veredicto

**NO listo para fusionar.** 2 bloqueantes + 7 importantes. La seguridad y el determinismo de la capa de servicio PASARON.

Evidencia: `python3 -m pytest -q` → 452 pasan (×3 ejecuciones, incluida `-p no:randomly`), determinista. `ruff check .` → exactamente los 3 avisos preexistentes (`config.py:3` I001, `storage/database.py:3` I001, `storage/database.py:156` UP037) — ningún aviso nuevo en ficheros de Task 10. Sondas en el host (transporte, cancelación, pair gate, resume status, agotamiento de cash) con fixture transports inyectados, solo localhost, sin red externa.

## Estado de la corrección

La **fase RED está escrita y commiteada** en `main` (commit `Add failing regression tests for Task 10 quality fixes (red phase)`). Suite actual: **452 pasan, 24 fallan**:

- `tests/test_transports.py` (nuevo, 185 líneas): 4 tests de reconexión de feeds ante cierres/handshakes protocolarios (B1).
- `tests/test_risk.py`: cash disponible en `_sizing` (B2), allow/deny en el límite, sell no gateado, absence of field skips gate.
- `tests/test_service.py`: cancelación sin tareas filtradas ni escrituras a BD cerrada (I1), agotamiento de cash no mata la run (B2), corto del ledger se rechaza y persiste (B2), escape del feed de referencia marca no-disponible con razón (B1), pérdida desnuda no realizada re-marca equity y dispara daily-loss (I4), pair-gate persistido como decisión bloqueada (I5), cierre de transports inyectados en salida normal y en fallo (I6), fallo del feed de mercado finaliza run `failed` (I7), reloj inyectado fija timestamps de ciclo de vida (I7), resume de complete-set no recompra (I2), y skip por fills existentes persiste `blocked_by` (I5/I2).
- `tests/test_storage.py`: migración **v6** con columna `blocked_by` en `risk_decisions`, `SCHEMA_VERSION = 6`, `reopen_run` limpia estado terminal y rechaza run desconocida (I3).

**La implementación NO está hecha**: `git status` muestra solo tests modificados; `src/` intacto. Un futuro agente debe implementar el código que pone estos 24 rojos en verde (TDD GREEN) y luego ejecutar la re-revisión acotada. Las 3 sondas de agotamiento de cash y de transporte fueron el disparador; el subagente despachado para implementar falló por un error de infraestructura (`Bad Request: {"model":"big-pickle"}`) DESPUÉS de dejar la fase RED, por eso el árbol quedó a medias.

## BLOQUEANTES

### B1 — Las excepciones reales de websockets no encajan en el vocabulario de reconexión de los feeds; desconexiones rutinarias matan la sesión

Ficheros/líneas:
- `src/prediction_engine/venues/transports.py:56-58` (`WebsocketsTransport.connect`) y `:43-44` (`recv`) dejan pasar las excepciones de websockets sin tocar.
- `venues/polymarket.py:173` y `feeds/reference.py:401-412` solo capturan `(ConnectionError, OSError, TimeoutError)`.

El desajuste: websockets 16 lanza subclases de `WebSocketException` en fallos rutinarios — `ConnectionClosedOK`, `ConnectionClosedError`, `InvalidMessage`, `InvalidHandshake`, `InvalidStatus` — y **ninguna hereda de `OSError`/`ConnectionError`/`TimeoutError`** (verificado por MRO). Los bucles de reconexión no las capturan, así que cada fallo a nivel de protocolo se escapa.

Escenarios de fallo (sondas):
- **Sonda A**: un servidor ws local acepta y luego hace `close(code=1011)` (lo que hace un balanceador de carga o el propio proveedor) → `ConnectionClosedError` escapa `MarketFeed.subscribe` → `_run_market_feed` lanza → `service.py:301-304` lo trata como fallo fatal de tarea → run finalizada `failed`, `stop_reason="ConnectionClosedError"`, en vez de reconectar y seguir grabando.
- **Sonda handshake**: servidor HTTP con 500 en el handshake → `InvalidMessage` no capturada. `ConnectionRefusedError` (TCP) SÍ se captura. Habilidad de reconexión correcta a nivel TCP, silenciosamente rota a nivel de protocolo.
- **Lado referencia**: la excepción escapada la captura `service.py:367`, que termina `_run_reference_feed` **permanentemente** (el bucle de reconexión vive DENTRO de `subscribe`, ya salido). Peor: la disponibilidad se dejó en `available=True` en `feeds/reference.py:374` (auth OK) y **ningún handler la actualiza** en esta ruta → `health().reference_available` reporta `True` para siempre mientras el feed está muerto → `_reference_usable()` sigue `True` → momentum corre sobre `_reference_history` congelado. Y `service.py:370` registra `reference_feed_stopped` con `reason=None`, que el serializador de campos de log descarta → la línea de log no lleva razón.

Comportamiento esperado: cualquier desconexión o fallo de handshake de websockets debe (a) mapearse dentro de `WebsocketsTransport` a `ConnectionError`/`OSError` antes de re-lanzar, o (b) incluirse en las tuplas `except` de reconexión de ambos feeds — para que `subscribe` reintente con backoff y la sesión sobreviva. Ante cualquier escape del `subscribe` del feed de referencia, la disponibilidad debe ponerse `available=False` con razón, y el log de parada debe llevar esa razón.

### B2 — `ValueError` no capturado al agotarse el cash paper mata la run y deja el resume bloqueado

Ficheros/líneas:
- `service.py:563-568` (`_handle_intent` llama a `ledger.record_fill(...)` SIN capturar `ValueError`).
- `storage/repositories.py:399-412` (`_apply_fill` lanza `ValueError("insufficient paper cash for run {run_id}: need …, have …")` en `:411`).
- `risk/engine.py:261-283` (`_sizing` no comprueba cash).
- `strategies/complete_set.py:249-261` (`on_event` dispara en cada evento de libro que cruza; sin memoria de "ya entré").
- `service.py:651-654` (`_portfolio_snapshot` cuenta solo exposición DESNUDA; una pareja hedged aporta `0`).

Cómo ocurre: el detector complete-set es puro y re-dispara en CADA evento de libro mientras el libro siga cruzando; los fills paper nunca consumen el libro, así que las entradas se apilan sin cota. Los límites por mercado (`max_market_exposure_eur`) y agregado (`max_aggregate_exposure_eur`) se basan en exposición desnuda, así que las parejas hedged aportan cero y el tope previsto (~40 EUR) nunca salta. El cash es la única cota y se aplica dentro del ledger. Cuando se agota, `record_fill` lanza `ValueError`, que nada captura: se propaga fuera de `_process_market_event` → la tarea `market-feed` lanza → `_supervise` re-lanza (`service.py:297-304`) → `run()` finaliza `status="failed", stop_reason="ValueError"` — toda la sesión muere por una condición financiera esperada, contradiciendo el contrato del módulo (`service.py:5-8`: "un fallo de estrategia o ejecución nunca puede perder la grabación" — las filas sobreviven, la sesión no).

**Sonda E** (30 rondas de `crossing_messages()` por el `CompleteSetStrategy` real, config por defecto — bankroll 50 EUR, coste por set ~4.75 EUR):
```
events: ['event=task_failed run_id=… task=market-feed error=ValueError']
outcome: ('raised', 'ValueError', 'insufficient paper cash for run …: need 2.7524750, have 0.4488500')
run row:   [{'status': 'failed', 'stop_reason': 'ValueError'}]
fills: 21    cash: 0.4488500
```

Por qué el resume queda bloqueado: reinicio → `has_fills` no puede bloquear (ver I2: los intent ids dependen del reloj, nunca estables tras reinicio) → primer evento que cruza → primer fill → cash aún 0.45 < 2.75 → `ValueError` otra vez → run `failed` en segundos, para siempre, hasta que el operador abandona la run y arranca una nueva. `stop_reason="ValueError"` (nombre de tipo desnudo) además es inútil como código para el operador.

Comportamiento esperado: el cash insuficiente es un resultado financiero RECHAZABLE, no un crash. `_handle_intent` debe capturar `ValueError` (al menos la variante de cash) de `record_fill`/`resolve_market` y convertirlo en una ejecución/decsión de riesgo rechazada persistida con un código de razón adecuado (p. ej. `INSUFFICIENT_CASH`), dejando la run viva. Además: añadir chequeo de cash/fondos disponibles en `_sizing` de riesgo (para que el rechazo ocurra en la decisión, pre-intent) y/o suprimir la re-entrada de complete-set mientras ya se tenga un set hedged completo de ese mercado (los fills paper no consumen el libro).

## IMPORTANTES

### I1 — `_supervise` filtra tareas hijas cuando a él mismo lo cancelan; tareas vivas escriben a BD cerrada
`service.py:290-296`: el bloque cancel+gather corre solo DESPUÉS de que `asyncio.wait` retorne normalmente. Un `CancelledError` entregado a `_supervise` lo salta. `run()` captura la cancelación (`service.py:231-233`), llama a `_finalize` → cierra la BD — mientras `market-feed` y `heartbeat` siguen vivos. Sonda B3: `sqlite3.ProgrammingError: Cannot operate on a closed database`. Alcanzable vía cancelación externa (teardown de `asyncio.run`, segundo Ctrl-C, embedding, tests). FIX: envolver `asyncio.wait` en `try/finally`; en el `finally` cancelar todas las tareas hijas y `await asyncio.gather(*tasks, return_exceptions=True)`.

### I2 — El guard `has_fills` del resume es vacío para las estrategias reales
`service.py:560-562` se basa en `intent_id`; los ids embeben reloj (`complete_set.py:227-230`, `momentum.py:334-340`) → nunca estables tras reinicio. Tras resume, el libro aún cruzando produce intent ids nuevos → `has_fills` nunca coincide → se recompran posiciones ya tenidas. Como las parejas hedged reportan exposición desnuda cero (B2), los límites no bloquean; solo queda el cash → eventual crash B2. FIX PREFERIDO (alinea con el determinismo de replay de Task 11): hacer los ids de oportunidad/intent deterministas derivados del contenido (sin reloj) para que el guard sí dispare. Si eso rompe tests aprobados de Task 7/8 de forma inaceptable, usar un guard a nivel de posición/clase de oportunidad. Mínimo: docstring honesto en `has_fills` + test de que un libro cruzando tras resume no recompra.

### I3 — La run reanudada conserva el `status`/`ended_at` de la sesión anterior
`service.py:249-258`: la ruta de resume nunca hace UPDATE de `runs`; `record_run` es `ON CONFLICT DO NOTHING`. Sonda D: durante una sesión reanudada activa, la fila muestra `status='stopped'`, `ended_at` viejo. Si la sesión 2 muere por SIGKILL, esos valores quedan permanentemente. FIX: en resume `UPDATE runs SET status='running', ended_at=NULL, stop_reason=NULL`. (Los tests RED ya prevén `LedgerRepository.reopen_run` y migración v6.)

### I4 — `mark_price` nunca se escribe; circuit breakers ciegos a pérdidas desnudas no realizadas; HANDOFF falso
`service.py:655` siempre cae a `cost_basis`; `LedgerRepository.mark_position` (`repositories.py:258`) NO tiene llamadores de producción; `risk/engine.py:158-172` lee daily_loss/peak de ese snapshot. HANDOFF:233 afirmaba como comportamiento actual que el mark price toma el libro mid/último snapshot — nada lo hace. FIX: marcar posiciones desde el libro mid/último snapshot en `_portfolio_snapshot` (para que daily-loss/drawdown vean pérdidas desnudas no realizadas), O corregir HANDOFF indicando que los circuit breakers son solo-realizado hoy. El test RED ya exige que una pérdida desnuda no realizada mueva el equity.

### I5 — Intents bloqueados por el pair gate persisten decisión `allowed=1` sin fila de intent ni razón
`service.py:546-559`: la decisión se registra antes del pair gate; el skip es solo-log (`pair_in_flight_blocked`); igual para `intent_skipped_existing_fills`. Sonda C: `pair-b allowed=1 reason=NULL` sin fila de intent → Task 12 cuenta de más. FIX: persistir el skip como decisión con código de razón dedicado (o campo `gate`/`blocked_by`). Los tests RED ya prevén la columna `blocked_by` (migración v6).

### I6 — `HttpxTransport.aclose` es código muerto; el `AsyncClient` nunca se cierra
`transports.py:31-33`, cero llamadores. `cli.py _run_record` lo construye y nada lo cierra → fuga del pool de conexiones por sesión. FIX: `_finalize` cierra `aclose()` del transporte si existe (`getattr(..., "aclose", None)`) en TODAS las rutas de salida de `run()` (incluidas fallo/cancelación). Test en RED ya previsto.

### I7 — Sin test para rutas de fallo/cancelación del supervisor, wiring CLI de `record` ni reloj inyectado
Añadir: (a) la conexión de mercado lanza → `runs.status=='failed'` + razón; (b) cancelar `run()` → sin fugas/`ProgrammingError`; (c) ≥1 test end-to-end de `_run_record` (ruta de error de config-load + override `--data-dir`); (d) un test inyectando `clock=`. Todos en RED ya previstos.

## CORRECCIONES DE DOCUMENTACIÓN REQUERIDAS (HANDOFF)

1. `:233` — "El mark price de posición toma el libro mid/último snapshot disponible" → **falso** (I4).
2. `:221` y `:247` — "se vacían SIEMPRE los outboxes … en un `finally`" → **falso para eventos duplicados** (early-return antes del `finally`, `service.py:391-395`). Limpio: drenar antes del early-return.
3. Falta mención de B2 (agotamiento de cash) e I2 (re-entrada en resume). Añadir viñetas "diferido" o arreglar.

## MENORES (hacer ahora, baratos)

- Drenar outboxes antes del early-return de duplicado (`service.py:391-395`).
- Eliminar constante muerta `MARKET_EVENT_WITHOUT_STRATEGY` (`service.py:103`).
- Incluir `str(exc)`/`exc_info=True` en logs `strategy_failed`/`reference_feed_failed`/`task_failed`.
- Pair gate: solo rastrear parejas en resultados que realmente llenaron; eliminar rama inalcanzable `live[0] != opportunity_id` (`service.py:602-607`).
- Query de `status`: `Decimal(quantity) != 0` (no texto `'0'`), acotar `last_event_at` a la run, error limpio si falta el esquema, escapar la URI `mode=ro`.
- Descubrimiento con cero mercados → log WARNING.
- Declarar atributos de repos en `__init__` (como None).
- Guardar fallo parcial de `_start_run` que deja una fila `running`.
- Citar valores de log o emitir JSON para que razones multi-palabra parseen.
- Corregir la sobreafirmación de determinismo en el docstring del servicio.

## NITS (hacer si trivial, si no diferir)

`is_closed` (nombre ambiguo); `as_log_fields` duplica `as_dict`; heartbeat hace `COUNT` de SQLite en cada tick; `event_type` redundante en `risk_rejected`; duplicación de config en tests; import inline en test; `except asyncio.CancelledError` muerto en `_run_reference_feed`; `FeeAdapter` instanciado dos veces por intent.

## SEGURIDAD — PASA

Ninguna credencial llega a logs o persistencia: el frame de auth de referencia va solo al cable (`feeds/reference.py:102-112`); el servicio registra solo nombres de tipo de excepción; diagnósticos redactados (`feeds/reference.py:536-549`); `config_fingerprint` enmascara `SecretStr` (verificado: no hay plaintext en `model_dump(mode="json")`; solo el SHA-256 hexdigest se persiste). `record status` usa SQL parametrizado + `mode=ro`; sin shell; las URLs ws de mercado/referencia no llevan secretos.

## DETERMINISMO Y TIEMPO — PASA (con nota)

`service.py` lee el reloj de pared solo vía el default inyectable `_utc_now` (`:106-107`) para run id/start/end; todas las decisiones de trading usan tiempo de evento (`event.received_timestamp`) o el `clock` inyectado; sin `time.monotonic`. El orden es un orden total real: el pipeline es totalmente síncrono entre awaits (append raw → book → estrategia → riesgo → gate → intent → fills → drain outbox); la tarea de referencia solo intercala en fronteras de await. Nota: ningún test inyectaba `clock` (I7).

## DISEÑO — RESPALDADO, con notas de acoplamiento

El pipeline síncrono de consumidor único está justificado: trabajo atado a SQLite en un solo loop, backpressure inherente en el generador async del feed, sin locks, y la cancelación no puede interrumpir una sentencia a medio escribir. Preocupaciones de acoplamiento: sondeo de capacidad de estrategia vía `getattr(strategy, "pop_opportunities")` (`service.py:531`) — no forma parte del Protocol `Strategy` (`strategies/base.py:64-74`); riesgo/executor se construyen en `__init__` y no son inyectables. Alcanzabilidad de config verificada: `[paper] max_book_age_seconds` (`config.py:122`) → `AppConfig.max_book_age_seconds` → `PaperExecutor` (`service.py:195`), cubierto por `tests/test_config.py:32-37`.

## Orden de corrección recomendado (Top 3 + resto)

1. **B1** — mapear `WebSocketException` → `ConnectionError`/`OSError` en `WebsocketsTransport` (o ampliar las tuplas de reconexión de ambos feeds); poner disponibilidad de referencia en `False` con razón ante cualquier escape; tests ws localhost (cierre 1011 + handshake fallido) probando reconexión.
2. **B2** — nunca dejar que una condición financiera esperada mate el grabador: capturar `ValueError` de `record_fill`/`resolve_market` en `_handle_intent` y convertirlo en decisión rechazada persistida con código de razón; añadir chequeo de cash en `_sizing`; y/o suprimir re-entrada de complete-set mientras ya haya un set hedged completo.
3. **I1 + I3 + docs** — `try/finally` en el ciclo de vida de tareas de `_supervise` (cancel + gather en TODAS las salidas); en resume `status='running'`, limpiar `ended_at`/`stop_reason`; corregir HANDOFF `:221`, `:233`, `:247` y añadir viñetas B2/I2.
4. I4, I5, I6, I7 + menores.

## Nota de continuidad

La fase RED ya commiteada fija el comportamiento esperado de B1/B2 y de I1–I7. El siguiente agente debe ejecutar la fase GREEN (implementar el código que pone los 24 tests en verde), correr `python3 -m pytest -q` (objetivo ≥ 476) y `ruff` (mantener 3 preexistentes), commitear en estilo del repo y lanzar una re-revisión acotada contra este documento.
