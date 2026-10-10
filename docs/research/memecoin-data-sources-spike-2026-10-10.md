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

## Piloto BigQuery y coste por tamaño de ticket (10-oct-2026)

**Piloto (pool PumpSwap GIGACRAFT/SOL `CcZjWv…`, 18:19–20:00 UTC del 9-oct):** 241 instrucciones del programa `pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA` (validado por resultado) filtradas en `Instructions` por la dirección del pool en `accounts`; saldos de `Transactions.post_token_balances` donde `owner` = pool (una vault por mint, WSOL y token). Reconstrucción vs 94 snapshots de GeckoTerminal: precio mediana −0,29 % (p90 0,29 %); reserva USD mediana +2,0 % (p90 2,3 %, desviación estable, causa no verificada). Coste ~20 GB de escaneo como máximo (≈2 % de la cuota). Scripts: `spikes/2026-10-10-bigquery-pilot-compare.py` (usa JSON en scratchpad, no conservados). **Límites:** un solo pool de PumpSwap (7 % de los snapshots); pump.fun (83 %) usa curva de bonding con reservas virtuales, sin probar; el pool murió a los pocos minutos.

**Coste ida y vuelta (`spikes/2026-10-10-roundtrip-cost.py`)**, con las comisiones por defecto del proyecto (`dex_fee_rate` 0,5 %, red 0,05 $/tx; **suposiciones, no comisiones verificadas de PumpSwap/pump.fun**) y la convención del simulador (cada orden contra las reservas del snapshot, impacto en ambas patas). Suelo solo comisiones: 2,0 % @10 $, 1,2 % @50 $, 1,0 % @250 $. Conservador, % del ticket:

| liquidez USD | 10 $ | 25 $ | 50 $ | 100 $ |
|---|---|---|---|---|
| 2.500 | 3,6 | 5,3 | 8,9 | 15,9 |
| 5.000 | 2,8 | 3,4 | 5,1 | 8,8 |
| 10.000 | 2,4 | 2,4 | 3,2 | 5,0 |
| 20.000 | 2,2 | 1,9 | 2,2 | 3,1 |

Liquidez de los 6.742 pools de Solana (último snapshot): mediana ~2.500 $; ≥5.000 $ solo el 14 %, ≥10.000 $ el 10 %, ≥20.000 $ el 8 %. Ticket máximo con coste ≤5 %: ~48 $ con 5 k$ de liquidez, ~99 $ con 10 k$, ~202 $ con 20 k$. El coste no incluye el riesgo de rug ni el movimiento de precio entre decisión y fill. Un test de 1–2 días es exploratorio: no sustituye los criterios de `memecoin-go-no-go.md`.

### Costes y callejones sin salida de BigQuery (10-oct-2026, tras el piloto)

Cuota gastada hasta aquí: ~45 GB de 1 TB/mes. Medido (dry-run o facturado real):
- Program IDs validados por resultado: pump.fun `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P` (29 k instrucciones en 10 min) y PumpSwap `pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA` (145 k en 10 min, incluye pools viejos).
- `Instructions`, 1 día: PumpSwap 26 GB, pump.fun 7,3 GB (firma, ts, accounts). **Solo trae instrucciones de nivel superior**: no hay inner instructions ni eventos con reservas (el `data` son los argumentos de la orden).
- `Token Transfers`: **descartada**: las filas de las firmas del piloto traen `value` y `mint` NULL y no son las patas del swap.
- `Transactions` (única fuente de reservas por `pre/post_token_balances`): una ventana de 1 h cuesta como el día completo en las columnas de balances (partición diaria): ~146 GB (solo post) o 253 GB (pre+post) por día sin filtro. El filtro `signature IN (…)` sí poda (clúster): 241 firmas = 17,7 GB facturados (= la cota del dry-run, que es fiable aquí). No se midió cómo escala el coste con miles de firmas.
- Consecuencia: el backfill de reservas es caro por día y hay que hacerlo en lotes planificados (ventanas muestreadas, solo `post_token_balances`, listas de firmas por lote), midiendo antes con dry-run. Para pump.fun (curva) las reservas reales deberían salir de saldos del token account de la curva y de `balance_changes` (SOL); las virtuales serían real + constantes: **hipótesis sin probar**.

### Escalón 1 (10-oct-2026): una hora de instrucciones de pump.fun y PumpSwap

Ventana 9-oct 12:00–13:00 UTC, `Instructions` agrupada por (programa, longitud de `data`, nº de cuentas). **Facturado ~7,3 GB** (dos ejecuciones de 3,63 GB: la segunda no salió de caché; acumulado del spike ≈ 52 GB de 1 TB). Todo es de nivel superior (no hay inner instructions).

El tipo de instrucción se identifica **localmente** decodificando base58 los primeros 8 bytes de `data` y comparando con `sha256("global:<nombre>")[:8]` (Anchor); en SQL no se puede decodificar base58 sin una UDF JavaScript (posible en BigQuery, sin probar). Reconocido ~96 % tras ampliar la lista de nombres (`create_v2`, `buy_exact_sol_in`, `buy_v2`, `sell_v2`…).

En esa hora (cifras de instrucciones, no de monedas distintas salvo indicación):
- pump.fun: 1.962 `create_v2` + 7 `create` (monedas nuevas), 8 `migrate` (graduaciones a PumpSwap), ~134 k `buy_exact_sol_in`, ~47 k `sell`, ~10 k `sell_v2`.
- PumpSwap: 110 `create_pool`, 161 `withdraw` (retirada de liquidez; incluye pools viejos), ~810 k buy/sell.
- Lectura (sin confirmar): solo ~0,4 % de las monedas nacidas en la hora se graduaron en ella; no es una tasa de graduación fiable (las recién nacidas no han tenido tiempo).

Implicación: el **rug por retirada de liquidez** (PumpSwap `withdraw`) y el **volcado del creador** en pump.fun (ventas de la cartera que ejecutó `create_v2`) se podrían medir con `Instructions` (7–26 GB por día) sin reconstruir reservas (153 GB). Falta comprobar: qué cuenta de `accounts` es el pool y cuál el creador/usuario en cada instrucción, y filtrar por discriminador dentro de BigQuery con una UDF JS.

## Giro a monedas consolidadas (10-oct-2026, decisión del usuario) y primer backtest exploratorio

El usuario decidió evitar monedas recién nacidas (mayor riesgo de rug) e ir a monedas medianas o grandes consolidadas; más adelante, estudiar el seguimiento de carteras grandes. El escalón 1b (medir rugs de recién nacidas) queda aparcado.

**Paso 1 (universo):** el colector no tiene consolidadas: de 9.346 pools, solo 1 en Solana y 0 en Base cumplen edad ≥ 12 h, liquidez ≥ 20 k$, volumen 24 h ≥ 50 k$ y ≥ 500 tx (solo ve `new_pools`). Universo alternativo: GeckoTerminal `/networks/solana/pools?sort=h24_volume_usd_desc` (páginas 1–9; la 10 dio 429): 175 pools; los de más volumen son pools de PumpSwap de < 2 días con volúmenes enormes y liquidez 0 (sospechosos). Filtro ≥ 14 días, liquidez ≥ 200 k$, base no stable/SOL: 20 pools, 15 tokens (PUMP, BP, RAY, ZEC, SPCX, HYPE, JUP, GRIFFAIN, STONK, GOOGLx, wNEAR, ORCA, CYBERLEEK, JEANPHIL, STRK; varios no son memes).

**Paso 2 (backtest, `spikes/2026-10-10-consolidated-ohlcv-backtest.py`, reglas fijadas antes de ejecutar):** velas de 15 min (~10 días por pool), entrada en la apertura de la vela siguiente, stop −10 % / take profit +20 % / cierre a 24 h, coste 2,5 % ida y vuelta, stop primero si ambos en la misma vela. Señales: ruptura (cierre > máximo de 4 h) y caída (−5 % en 1 h) frente a entrada al azar con las mismas salidas.
- Principal: ruptura n=441 media neta −2,39 %; caída n=182 −1,90 %; azar n=575 −2,55 %; diferencias con el azar +0,16 % (IC95 −1,02/+1,33) y +0,65 % (IC95 −1,36/+2,81).
- Sensibilidad (stop −5 % / tp +10 %): ruptura −2,47 %, caída −3,05 %, azar −2,40 %; diferencias −0,07 % y −0,65 %, IC que incluyen 0.
- **Lectura: no se detecta ventaja; el resultado neto ≈ el coste.** Cautelas: 15 pools y ~10 días; universo elegido por volumen de hoy (sesgo de supervivencia); operaciones solapadas (los IC son optimistas, demasiado estrechos); incluye tokens que no son memes; los fills en el stop son optimistas ante gaps; el coste del 2,5 % es una suposición. No es evidencia ni a favor ni en contra de ninguna estrategia.
