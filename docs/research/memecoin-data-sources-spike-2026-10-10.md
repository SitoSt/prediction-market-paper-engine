# Spike: ¿datos de Solana gratis en vez de recolectarlos? (10-oct-2026)

Spike (pregunta de viabilidad, salida = recomendación, no código que se conserve). Solo lectura: no se tocó el colector ni `data/memecoin.db`. Script descartable y reproducible: `docs/research/spikes/2026-10-10-gt-ohlcv-probe.py` (los JSON de salida estaban en `/tmp/spike/` y no se conservan).

## Pregunta del usuario

Solana es una blockchain pública: ¿hace falta recolectar los datos nosotros (con huecos y errores) o se pueden buscar a posteriori sin pagar? (Contraste: el formato up/down de Polymarket, que implicaba pagar por datos.)

## Hechos medidos en nuestros datos (10-oct-2026, ~15 h de recolección)

- Colector vivo, pero 206 de 238 líneas del log son `memecoin_rate_limited` (429 de GeckoTerminal): esa es la fuente de los vacíos.
- `meme_snapshots`: solana 7.973 snapshots / 2.422 pools (~3,3 por pool); base 4.051 / 615 (~6,6). Muy poco para trayectorias.
- Solo vemos pools que devuelve `new_pools`: los pools que mueren antes de muestrearse no existen para nosotros (sesgo de supervivencia en la línea nula `random_eligible`).
- Se gastan peticiones en pools muertos: `2Rw6…` tuvo 2 trades en toda su vida (18:19 del 9-oct) y se le tomaron 33 snapshots durante 15 h; `12Gm…` vivió 23 s y su único snapshot es 4 min posterior.

## Sondeo 1 (hecho): GeckoTerminal OHLCV + trades por pool (3 pools, 8 s entre llamadas)

- `/networks/solana/pools/{pool}/ohlcv/minute?aggregate=1&limit=1000`: histórico desde la creación del pool, gratis y sin clave. **Solo devuelve velas de minutos con trades** (un hueco = nadie operó, no dato perdido).
- `/pools/{pool}/trades`: por trade trae `tx_hash`, `tx_from_address`, `kind`, importes y precios en USD. **Máximo 300 trades (últimos)**: en `2QV5…` se llenó en 8 min y se perdieron los 2 primeros minutos (velas desde 09:34, trades desde 09:36). En pools calientes solo las velas cubren el origen.
- **Ni velas ni trades traen liquidez/reservas** (`reserve_in_usd`), que el simulador necesita para slippage. Solo la tenemos en los instantes en que ya hay snapshot.

Conclusión: el OHLCV rellena huecos de precio/volumen sin depender de la cadencia del colector; **no** resuelve la liquidez.

## Sondeo 2 (HECHO el 10-oct-2026, solo búsqueda web/documentación; sin consultas reales)

Resultado: **viable con salvedades, no verificado de extremo a extremo.** Ninguna fuente gratuita da swaps + reservas por trade ya listos; las reservas hay que reconstruirlas de los saldos de vault pre/post (suposición técnica, no confirmada en documentación).

**BigQuery** (`bigquery-public-data.crypto_solana_mainnet_us`):
- Verificado: existe; sin aviso de deprecación; reestructurado con Token Terminal (particiones diarias, Instructions clusterizada por `executing_account`). Free tier de 1 TB/mes de consulta y sandbox sin tarjeta (necesita proyecto GCP).
- Verificado: ingesta con fallos recurrentes (parada 31-mar→6-abr-2025; último `block_timestamp` del 19-nov-2025 visto el 25-nov-2025). Fecha del último bloque hoy: **no verificada**.
- Coste (cifras de Token Terminal; conversión a TB nuestra): un día completo sin filtro ≈ 0,6 TB (1–2 días/mes de cuota); filtrando por programa del DEX ≈ 4 GB.
- **No verificado:** que `transactions` traiga `pre/post_token_balances` (la doc oficial fetcheada solo cubre EVM). Existen datasets decodificados de pump.fun, Raydium y Orca, pero los de Token Terminal parecen venir por Marketplace, posiblemente de pago. No se vio Meteora ni PumpSwap por separado.
- Dificultad: Orca/Raydium (vaults SPL) baja; PumpSwap/pump.fun (reservas virtuales en cuenta de estado, IDL) media; Meteora DLMM (bins) alta. Los rugs sí aparecen.

**Otras fuentes:**
- Helius free: 1M créditos/mes, 10 req/s, llamadas archival 10 créditos; `getTransactionsForAddress` exige plan de 49 $/mes. Sirve para muestras de cientos de pools, no un universo.
- Old Faithful: ledger completo gratis (verificado), con balances pre/post; épocas de muchos TB (tamaño sin medir), parseo propio, términos sin leer. Jetstreamer (docs.rs) podría ayudar, sin evaluar.
- Dune: descartado (desde el 10-sep-2026 la cuenta gratis es 14 días de prueba y luego solo lectura). Bitquery: descartado (retención 12 h–30 d). Flipside, Birdeye: sin verificar.
- Términos de uso para guardar datos: **no revisados en ninguna fuente.**

**Comprobación real hecha el 10-oct-2026 (gcloud/bq con proyecto sandbox `prediction-engine-sandbox`, sin facturación; el dataset público se lee desde un proyecto propio):**
- Verificado: `Transactions` (partición diaria, clúster por `signature`) trae `pre_token_balances` y `post_token_balances` (RECORD REPEATED), además de `log_messages` y `balance_changes`. `Instructions` (partición diaria, clúster por `program_id`) trae `program_id`, `accounts`, `data`, `parsed`, `params`. Hay también `Token Transfers`.
- Verificado: está al día: último `block_timestamp` 2026-10-10 17:58:38 UTC; 1.198.197.266 transacciones en 3 días (~400 M/día).
- Coste medido: escanear solo `block_timestamp` de 3 días = 11,9 GB (dry-run). Un día entero con columnas de balances será bastante mayor: medir con dry-run antes de cada consulta y usar siempre `--maximum_bytes_billed`.
- Aún no probado: reconstruir reservas de un pool concreto (el siguiente paso es filtrar `Instructions` por `program_id` de un DEX y unir con `Transactions` por `signature`) ni el volumen real que cuesta un día de swaps de PumpSwap/Raydium.

**Siguiente paso mínimo:** prueba piloto con un solo DEX y un solo día, con dry-run previo. Si falla, plan B: Helius free en muestra acotada u Old Faithful (medir primero el tamaño de una época).

Idea original del sondeo: cada swap lleva en su metadata `preTokenBalances`/`postTokenBalances` de las vaults del pool, de modo que se reconstruyen precio y reservas en cada trade (más fino que un snapshot) y se ven todos los pools, incluidos los rugs. Ventajas: evaluar el pasado hoy en vez de esperar 4 semanas (con periodos disjuntos de calibración/evaluación) y eliminar el sesgo de supervivencia.

Candidatas (NO verificadas en esta sesión; por conocimiento general):
- Google BigQuery, dataset público de Solana (cuota gratuita mensual de consulta): comprobar que existe, que está al día (2026) y que cabe en la cuota; ver si trae token balances de vaults.
- Planes gratuitos de Helius / Dune / Bitquery / Flipside (créditos limitados).
- Archivos Old Faithful (gratis, enormes).
- RPC público de Solana: inviable a escala (límites estrictos, sin historial profundo, un `getTransaction` por swap). Cada DEX (pump.fun/PumpSwap, Raydium, Meteora, Orca) tiene formato distinto y habría que parsearlo.

## Cautelas

- El simulador consume `raw_json` de GeckoTerminal: otra fuente exige un normalizador nuevo (no es un cambio mínimo).
- Los criterios de `memecoin-go-no-go.md` se fijaron antes de mirar datos. Usar un backfill no los rompe **siempre que no se ajusten después**; dejarlo escrito si se usa. Confirmar también los términos de uso de GeckoTerminal/CoinGecko sobre conservar datos (ya señalado en `memecoin-viability-2026-10-09.md`).

## Siguientes pasos (en orden)

1. **Sondeo 2** (arriba): decidir si BigQuery (u otra fuente gratuita) da reservas/trades históricos de Solana. Solo lectura, sin tocar el colector.
2. **Cambio barato en el colector (sin decidir; pedir confirmación al usuario antes de tocar nada):** dejar de re-muestrear pools sin actividad (p. ej. por `transactions.m5`) para liberar presupuesto de peticiones. No reiniciar el colector sin necesidad (pierde el seguimiento en memoria).
3. Si el sondeo 2 es positivo: brainstorming (ruta arquitectónica) para un normalizador/backfill on-chain que alimente el mismo simulador, con spec escrito antes del plan.
4. Hacer copia (`sqlite3 data/memecoin.db ".backup copia.db"`) antes de cualquier evaluación.
