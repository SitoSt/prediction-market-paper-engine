# CLAUDE.md

Guía para Claude Code (claude.ai/code) en este repositorio. Aquí solo viven las reglas operativas, los comandos y la arquitectura mínima; todo lo demás está en Obsidian.

## Base de conocimiento: Obsidian (leer primero)

**La fuente de verdad del desarrollo es el vault J-Project de Obsidian**, carpeta `Proyecto/prediction-market-paper-engine/`, ficha `prediction-market-paper-engine` (mapa de todo lo demás). Acceso con el MCP `obsidian` y la skill `obsidian-j-project` (Obsidian abierto con el vault Jota-Project; si el MCP no responde, avisa al usuario y no reintentes en bucle).

1. **Antes de tocar nada**: lee con `vault_read` la ficha `Proyecto/prediction-market-paper-engine/prediction-market-paper-engine.md` y `PE Roadmap.md` (estado, próximo paso, pendientes). Busca con `search_simple` o `search_query` (`frontmatter.repo == "prediction-market-paper-engine"`) antes de asumir que algo no existe. Lee también `CLAUDE.md` y `IA y reglas/Guia-MCP-Obsidian.md` del vault.
2. **Todo lo que no es código va al vault, no a este repo**: specs, planes de ejecución, investigación, conclusiones, decisiones, notas, handoff y estado. Esto **sustituye** la ruta por defecto de las skills (`superpowers:brainstorming`, `writing-plans`, etc. escriben en `docs/superpowers/...`: aquí se redirige al vault). Rutas: specs en `Notas/Specs/PE Spec - <Tema>`, planes en `Notas/Planes/PE Plan - <Tema>`, investigación en `Notas/Investigación/`, decisiones en `Decisiones/PE Decisión - <Tema>`, fases en `Fases/PE Fase N - <Nombre>`, ideas en `Ideas/PE Idea - <Tema>`. Prefijo `PE`, propiedad `repo: prediction-market-paper-engine` en toda nota.
3. **No crear ficheros nuevos en `docs/`.** El repo guarda código, tests, config y fixtures. `docs/` es el archivo histórico previo a la migración (git conserva el original de todo).
4. **Excepción: los preregistros** (`docs/research/memecoin-go-no-go.md`, `docs/research/agent-loop-preregistration.md` y `docs/research/memecoin-go-no-go-v2.md`, el vigente para el operador v2) se quedan en git: el commit fechado antes de mirar datos es su prueba de que no se ajustaron después. El vault solo resume sus criterios y enlaza el fichero.
5. **Al terminar una sesión**: actualiza la nota que toque (Roadmap, Fase, decisiones) y añade una línea en `Diario/Diarias/YYYY-MM-DD.md` (`Actividad IA`). Persiste todo antes de terminar.
6. El servidor Ubuntu donde correrá el operador **no tiene acceso al vault** (el MCP solo funciona en el Mac con la app abierta): lo que un agente de servidor necesite debe estar en el código, la config o este fichero.

## Proyecto

`prediction-engine`: recolector y simulador **solo paper** de datos públicos de Polymarket y de meme coins de Solana (Python 3.12+). Mide si existe ventaja ejecutable tras comisiones, profundidad, latencia y fills parciales. **No debe** contener modo live, signing de órdenes, claves privadas, wallets ni endpoints de trading real. Las carteras de 50 € y 100 € (y los 0,2 SOL del operador v2) son escenarios paper; "no-go" o "seguir recogiendo datos" es un resultado válido. Ninguna estrategia se da por rentable.

## Comandos

```sh
python3.12 -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'
python3 -m pytest -q                              # suite completa (pytest-asyncio; pythonpath=src)
python3 -m pytest tests/test_service.py -q        # un fichero
python3 -m pytest tests/test_service.py::test_x   # un test
ruff check src tests
prediction-engine record [--config config/example.toml] [--data-dir DIR] [--resume RUN_ID]
prediction-engine status [--run-id RUN_ID]        # lectura solo-lectura de la SQLite
prediction-engine strategies                      # lista las estrategias registradas
prediction-engine memecoin collect|replay|report|compare
prediction-engine memecoin operate|operator-status|operate-replay   # operador v2 (paper), con --config config/example.toml
prediction-engine memecoin evaluate --stage check|open   # check: revisión a ciegas; open: apertura ÚNICA de resultados
prediction-engine web [--demo [replay|synthetic]] [--data-dir DIR] [--port 8765] [--allow-origin URL]   # interfaz web de SOLO lectura
(cd web && npm ci && npm run build)  # regenera src/prediction_engine/web/static/ (versionado; no editar a mano); `npm test` ahí = tests del frontend
```

`replay --from/--to` (ISO-8601 con zona; `--data-dir`, `--run-id`, `--speed`) escribe `DATA_DIR/<run-id>.db` sin tocar `paper.db`. `report --run-id` (busca en `paper.db` y en `<run-id>.db`) imprime el informe JSON; `--sensitivity-latency-ms a,b --from --to` añade replays por latencia. Sin instalar el paquete: `PYTHONPATH=src python3 -m prediction_engine ...`. Flujo completo de investigación y `compare`: nota `PE Guía de uso` del vault.

Verifica siempre ejecutando la suite (estado a 25-dic-2026: 1546 tests verdes de Python y 558 del frontend en `web/`; `ruff` 0.17 da 7 avisos preexistentes, 3 en `config.py` y `database.py` y 4 `noqa` sobrantes en tests: no añadir más).

## Reglas vigentes que afectan a cualquier agente

- **Recolector V1 de meme coins PARADO** desde el 11-oct-2026 por petición del usuario: no debe correr en su Mac (lo ejecutará en su servidor Ubuntu). No lo relances sin que lo pida; no hay proceso, `caffeinate`, launchd, cron ni fichero PID. Parada limpia, si algún día corre: `kill -INT <pid>`.
- **Polymarket está bloqueado en España** (DGOJ, 26-may-2026, bloqueo TLS por dominio): el recolector de Polymarket no arranca desde la red del usuario.
- **Datos**: `data/` y `logs/` están ignorados por git. Lo recogido hasta el 11-oct-2026 es solo prueba de humo; las 8 semanas y 500 entradas mínimas del go/no-go v2 cuentan desde el corte del operador v2 (lo más tardío entre su arranque en el servidor y el commit del preregistro). Los resultados se abren una sola vez, como tarde en la semana 26. Hasta entonces ninguna conclusión de rentabilidad es válida. Inventario en la nota `PE Estado de datos`.
- **Los criterios go/no-go se fijaron antes de mirar datos y no se ajustan después.**
- **`git push` y cualquier publicación requieren confirmación expresa del usuario** (`main` se subió a `origin/main` el 9-oct con su confirmación; el resto, no).
- `strategies_user/Post_X.md` es un post de X pegado por el usuario (sin versionar): es publicidad, no una especificación.
- Reglas de trabajo del usuario: usar subagentes donde de verdad paralelicen; explicar en español sencillo y con pocas cifras; las decisiones de mercado y estrategia las propone un consejo de agentes con asesor, no el usuario.
- Orden de precedencia ante contradicciones: petición humana actual > spec de diseño del motor > plan. Las enmiendas del 11-oct mandan sobre lo decidido el 10-oct.

## Arquitectura

Pipeline determinista de un solo consumidor, orquestado por `service.py` (`RecordService`; config inyectada en el constructor, `run(resume_run_id, stop_event) -> run_id`; transportes y reloj inyectables para que los tests no toquen red ni reloj real):

`venues/polymarket.py` (Gamma discovery + WS público de mercado) y `feeds/reference.py` (precios de referencia/TWAP) → **raw event persistido primero** (log append-only; si falla una estrategia no se pierde la grabación; eventos duplicados por id estable se omiten) → `domain.BookState` → `strategies/` (`complete_set`, `momentum` como benchmark; emiten `OrderIntent` con `risk_constraints`, p. ej. `net_edge`) → `risk/engine.py` (gate puro y determinista, recibe `now`, nunca llama al reloj; cada decisión se persiste en `risk_decisions`) → `execution/paper.py` (fills sintéticos síncronos, ledger transaccional) → `storage/`.

`replay/` no tiene pipeline propio: `ReplayRunner` abre una sesión offline de `RecordService` (`begin_offline_session`/`ingest`) y le alimenta eventos y precios de referencia ordenados por recepción; así record y replay comparten lógica. Los ids de oportunidad/intent de las estrategias se derivan del contenido (sin reloj) para que replay y resume los reconozcan.

El paquete `src/prediction_engine/memecoin/` (datos en `data/memecoin.db`, migración v7) contiene el recolector, el simulador, el motor v2 (`plan.py`, `engine_v2.py`) y la capa de agentes; línea nula `random_eligible`; una entrada por pool y ejecución; la tasa de rug es una **suposición**. Diseño en las notas `PE Spec - ...` del vault.

Piezas clave:
- `domain/`: modelos Pydantic estrictos; dinero/cantidades siempre `Decimal` (guardado como texto en SQLite), timestamps UTC tz-aware (se rechazan naive). Comisión desconocida es `UnknownFee`, nunca cero implícito.
- `risk/`: orden fijo de comprobaciones (kill switch → pérdidas → mercado/fee → frescura de feeds → edge → límites → libro/liquidez). `RiskReason` son códigos estables persistidos verbatim. `[risk] minimum_net_edge` es el gate autoritativo (el de `[strategy]` solo criba). El kill switch no se resetea a mitad de run.
- `storage/`: SQLite con migraciones versionadas, WAL; fills/posiciones idempotentes por fill id; raw events: `iter_replay` ordena por recepción + id de inserción (el orden del pipeline en vivo). Aritmética con contexto Decimal explícito de 50 dígitos, `ROUND_HALF_EVEN`, independiente del contexto global.
- `config.py`: configuración estricta, solo `mode = "paper"`; secretos opcionales vía variables de entorno (`.env.example`) como `SecretStr`. Ejemplo comentado en `config/example.toml`.

## Interfaz web (solo lectura)

`prediction-engine web` sirve en `127.0.0.1:8765` los datos grabados (WebSocket + `/api/health` + `/api/snapshot`). En el servidor se abre con un túnel (`ssh -L 8765:127.0.0.1:8765 <servidor>`; si el puerto local es otro, `--allow-origin http://localhost:PUERTO`). `--demo` repite snapshots grabados con apertura inmutable (no crea ficheros) y `--demo synthetic` genera datos inventados, siempre etiquetados. No se expone fuera de loopback sin autenticación. `src/prediction_engine/web/` no puede importar `execution/`, `service.py` ni `risk/`, ni contener SQL de escritura: lo vigila `tests/test_web_guardrails.py`. El estático (`src/prediction_engine/web/static/`) está versionado y se regenera desde `web/`; el servidor no tiene Node. La vista 3D carga `three` bajo demanda (trozo aparte en `static/assets/`) y se verifica a mano en Chrome. Diseño en el vault: `PE Spec - Interfaz web en tiempo real`.

## Convenciones del repo

- TDD: test en rojo primero, luego implementación; commits pequeños en el estilo existente (inglés, imperativo, p. ej. "Harden record service contracts and tests").
- Código, comentarios y mensajes de commit en inglés; la documentación del vault, en español.
- Datos grabados en `data/` (ignorado salvo `.gitkeep`); fixtures de proveedores en `tests/fixtures/`.
