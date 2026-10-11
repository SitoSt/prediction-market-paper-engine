# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Proyecto

`prediction-engine`: recolector y simulador **solo paper** de datos públicos de Polymarket (Python 3.12+). Mide si existe ventaja ejecutable tras comisiones, profundidad, latencia y fills parciales. **No debe** contener modo live, signing de órdenes, claves privadas, wallets ni endpoints de trading real. Las carteras de 50 € y 100 € son escenarios paper; "no-go" o "seguir recogiendo datos" es un resultado válido. Ninguna estrategia se da por rentable.

## Comandos

```sh
python3.12 -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'
python3 -m pytest -q                              # suite completa (pytest-asyncio; pythonpath=src)
python3 -m pytest tests/test_service.py -q        # un fichero
python3 -m pytest tests/test_service.py::test_x   # un test
ruff check src tests
prediction-engine record [--config config/example.toml] [--data-dir DIR] [--resume RUN_ID]
prediction-engine status [--run-id RUN_ID]        # lectura solo-lectura de la SQLite
```

`replay --from/--to` (ISO-8601 con zona; `--data-dir`, `--run-id`, `--speed`) escribe `DATA_DIR/<run-id>.db` sin tocar `paper.db`. `report --run-id` (busca en `paper.db` y en `<run-id>.db`) imprime el informe JSON; `--sensitivity-latency-ms a,b --from --to` añade replays por latencia. Sin instalar el paquete: `PYTHONPATH=src python3 -m prediction_engine ...`.

## Estado y documentos que mandan

Lee **`docs/HANDOFF.md`** (sección "ESTADO ACTUAL") antes de tocar nada: el desarrollo sigue un plan por tareas con revisión de spec y calidad. Orden de precedencia ante contradicciones: petición humana actual > `docs/superpowers/specs/2026-10-08-paper-market-engine-design.md` > `docs/superpowers/plans/2026-10-08-paper-market-engine.md`. `PROMP.md` es la petición original. Los reportes en `.superpowers/sdd/` documentan la ejecución del plan.

Estado (9-oct-2026): Tasks 1–13 implementadas; Task 10 con sus arreglos de calidad aplicados (pendiente re-revisión acotada). Hecho el 9-oct: realismo de paper (consumo de liquidez + latencia diferida), redescubrimiento de mercados con reintentos, registro/comparador de estrategias (`strategies_user/`, `docs/research/`). Pendiente: verificar `docker build` y la conexión en vivo. Suite verde (534); `ruff` tiene 3 avisos preexistentes (`config.py`, `database.py`) — no añadir más. Verifica ejecutando la suite.

## Meme coins (paper, solo lectura): fusionado en `main` el 9-oct-2026

La V1 de investigación de meme coins y el motor v2 (plan A, fusionado el 11-oct-2026) están en `main` (735 tests verdes, `ruff` con los 3 avisos de siempre; 695 antes del motor v2). `main` se subió a `origin/main` (GitHub) el 9-oct-2026 con confirmación del usuario; cualquier `git push` posterior también requiere su confirmación explícita. Léelo: `docs/superpowers/specs/2026-10-09-memecoin-research-env-design.md`, el plan del mismo día, `docs/superpowers/reviews/2026-10-09-memecoin-final-review.md` (rulings y menores diferidos), `docs/research/memecoin.md` (cómo usarlo), `docs/research/memecoin-viability-2026-10-09.md` (evidencia externa) y `docs/research/memecoin-go-no-go.md` (criterios fijados **antes** de mirar datos: no se ajustan después).

Comandos: `prediction-engine memecoin collect|replay|report|compare`. Paquete `src/prediction_engine/memecoin/`; datos en `data/memecoin.db` (migración v7). Línea nula: `random_eligible`. La tasa de rug es una **suposición**. Una entrada por pool y ejecución.

**Recolector V1 de pools nuevos: PARADO desde el 11-oct-2026** (el usuario lo pidió: no debe correr en su Mac; lo ejecutará en su servidor Ubuntu cuando lo tenga). No hay proceso, ni `caffeinate`, ni launchd/cron, ni fichero PID. No lo relances en el Mac sin que el usuario lo pida. Comando (referencia): `PYTHONPATH=src nohup python3 -m prediction_engine memecoin collect --data-dir data` (parar limpio con `kill -INT <pid>`). Recogió 106 115 snapshots entre el 9 y el 11-oct (universo de pools nuevos, solo prueba de humo, ver "Estado de datos"); los ficheros siguen en `data/memecoin.db` y `logs/memecoin-collect.log` (ignorados por git). Ojo: ese recolector es del universo que se descartó el 11-oct (pools recién creados); el plan B lo sustituye por un feed de tokens consolidados (Jupiter + GeckoTerminal).

Spike del 10-oct-2026 sobre obtener datos de Solana sin recolectarlos (OHLCV de GeckoTerminal hecho; ruta on-chain/BigQuery pendiente): `docs/research/memecoin-data-sources-spike-2026-10-10.md`.

Capa de agentes (fusionada en `main` el 11-oct-2026): spec `docs/superpowers/specs/2026-10-11-agent-loop-paper-design.md`, plan `docs/superpowers/plans/2026-10-11-agent-loop-paper-rules-provider.md` y criterios fijados en `docs/research/agent-loop-preregistration.md`. `rules` es determinista, así que el replay recalcula el veredicto y no guarda juicios; solo se guardan en `meme_judgments` para proveedores LLM (plan 2).

Roadmap y próximo punto (11-oct-2026): `docs/ROADMAP.md`. Próximo: operador paper en directo v2 con universo de monedas consolidadas y 0,2 SOL (Enmienda 2 del consejo, 11-oct; spec `docs/superpowers/specs/2026-10-11-live-paper-operator-v2-design.md`, aprobado por el usuario el 11-oct-2026; destino: servidor Ubuntu 24/7; el Mac es solo desarrollo). Plan A (motor v2: `memecoin/plan.py`, `memecoin/engine_v2.py`, ajustes `plan_*`/`capital_sol`/`operator_rug_rate`...) está **fusionado en `main`** (plan `docs/superpowers/plans/2026-10-11-operator-v2-plan-a-engine.md`, revisión y decisiones en `docs/superpowers/reviews/2026-10-11-plan-a-engine-review.md`); aún no está cableado en replay/operador (plan C). **Siguiente: plan B (feed y vigilancia)**: punto de partida en `docs/superpowers/plan-b-kickoff.md`. Interfaz web: por planificar (la especifica el usuario).

Estado de datos: lo recogido hasta el 11-oct-2026 solo vale como prueba de humo (el Mac se durmió ~25 de 41 h, el tope de 300 pools dejó sin vigilar a los pools nuevos y no existe bootstrap): el consejo del 11-oct (`docs/research/council/2026-10-11-decision-record.md`) decidió un recolector v2 y un simulador v2 con nuevo corte; las 4 semanas y 500 entradas se cuentan desde ese corte. Evalúa solo con los criterios de `docs/research/memecoin-go-no-go.md` (500+ entradas, 4+ semanas). Hasta entonces ninguna conclusión de rentabilidad es válida; "no-go / seguir recogiendo datos" es un resultado legítimo. Polymarket está bloqueado en España por la DGOJ desde el 26-may-2026 (bloqueo de TLS por dominio en la red del usuario): el recolector de Polymarket no arranca desde allí.

Reglas de trabajo que pidió el usuario: usar subagentes donde de verdad paralelicen, persistir todo (memoria, `docs/HANDOFF.md`, este fichero) antes de terminar, y no hacer `git push` ni publicar sin su confirmación explícita. `strategies_user/Post_X.md` es un post de X que pegó el usuario (sin versionar; es publicidad, no una especificación).

## Arquitectura

Pipeline determinista de un solo consumidor, orquestado por `service.py` (`RecordService`; config inyectada en el constructor, `run(resume_run_id, stop_event) -> run_id`; transportes y reloj inyectables para que los tests no toquen red ni reloj real):

`venues/polymarket.py` (Gamma discovery + WS público de mercado) y `feeds/reference.py` (precios de referencia/TWAP) → **raw event persistido primero** (log append-only; si falla una estrategia no se pierde la grabación; eventos duplicados por id estable se omiten) → `domain.BookState` → `strategies/` (`complete_set`, `momentum` como benchmark; emiten `OrderIntent` con `risk_constraints`, p. ej. `net_edge`) → `risk/engine.py` (gate puro y determinista, recibe `now`, nunca llama al reloj; cada decisión se persiste en `risk_decisions`) → `execution/paper.py` (fills sintéticos síncronos, ledger transaccional) → `storage/`.

`replay/` no tiene pipeline propio: `ReplayRunner` abre una sesión offline de `RecordService` (`begin_offline_session`/`ingest`) y le alimenta eventos y precios de referencia ordenados por recepción; así record y replay comparten lógica. Los ids de oportunidad/intent de las estrategias se derivan del contenido (sin reloj) para que replay y resume los reconozcan.

Piezas clave:
- `domain/`: modelos Pydantic estrictos; dinero/cantidades siempre `Decimal` (guardado como texto en SQLite), timestamps UTC tz-aware (se rechazan naive). Comisión desconocida es `UnknownFee`, nunca cero implícito.
- `risk/`: orden fijo de comprobaciones (kill switch → pérdidas → mercado/fee → frescura de feeds → edge → límites → libro/liquidez). `RiskReason` son códigos estables persistidos verbatim. `[risk] minimum_net_edge` es el gate autoritativo (el de `[strategy]` solo criba). El kill switch no se resetea a mitad de run.
- `storage/`: SQLite con migraciones versionadas (actualmente v6), WAL; fills/posiciones idempotentes por fill id; raw events: `iter_replay` ordena por recepción + id de inserción (el orden del pipeline en vivo). Aritmética con contexto Decimal explícito de 50 dígitos, `ROUND_HALF_EVEN`, independiente del contexto global.
- `config.py`: configuración estricta, solo `mode = "paper"`; secretos opcionales del feed de referencia vía variables de entorno (`.env.example`) como `SecretStr`. Ejemplo comentado en `config/example.toml`.

## Convenciones del repo

- TDD: test en rojo primero, luego implementación; commits pequeños en el estilo existente (inglés, imperativo, p. ej. "Harden record service contracts and tests").
- La documentación de handoff/plan/specs está en español; el código, comentarios y mensajes de commit en inglés.
- Datos grabados en `data/` (ignorado salvo `.gitkeep`); fixtures de proveedores en `tests/fixtures/`.
