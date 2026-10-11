# Consejo 11-oct-2026: universo y datos para monedas medianas/grandes (investigador de universo y datos)

Solo paper. [V] = verificado por mí hoy (petición real de solo lectura o doc leída); [S] = suposición o de memoria.

**Aviso claro:** cambiar de monedas pequeñas a medianas no trae por sí solo ventaja. Solo cambia el tipo de riesgo (menos rug, más "coste = todo el resultado"). El backtest del 10-oct ya dio neto ≈ −coste. Todo lo de abajo es para medir bien, no para prometer beneficio.

## 1. Fuente de descubrimiento: Jupiter Token API (la mejor, gratis)

- [V] `GET https://api.jup.ag/tokens/v2/tag?query=verified` (también `lite-api.jup.ag`, en fase de retirada según su doc de migración) devolvió **3.933 tokens en UNA petición** (5,3 MB). Cada token trae ya: `liquidity`, `mcap`, `fdv`, `stats5m/1h/6h/24h` (buyVolume, sellVolume, numTraders, numBuys/Sells), `firstPool.createdAt` (edad), `holderCount`, `mintAuthority`, `freezeAuthority`, `audit.topHoldersPercentage`, `audit.devMints`, `organicScore`, `tags` (meme, stable, lst, stocks, strict, ...).
- [V] Sin clave: 0,5 peticiones/s; con clave gratis 1/s; ventana de 60 s. Fuente: https://developers.jup.ag/docs/llms.txt (Rate Limits). Las listas por categoría (`toptraded/24h`, `toporganicscore/24h`) devuelven **máx. 100** por llamada [V: limit=200 dio 100].
- [V] Con reglas aproximadas (edad ≥14 d, liquidez ≥50 k$, vol 24 h ≥100 k$, sin stable/LST/acciones tokenizadas/RWA): **114 tokens**, 23 con tag `meme`. Con edad ≥30 d, liq ≥100 k$, vol ≥250 k$: 71 (16 meme). El universo es de ~70–130 tokens: pequeño y manejable. Incluye muchos no-memes (XMR, DOGE envueltos, wNEAR...): hace falta decidir si se filtra por tag `meme` o se acepta todo (decisión de preregistro).
- Cautelas [V]: la liquidez de Jupiter es a nivel de token (suma de pools), no del pool que se opera; `liquidity` de algunos tokens es de sintéticos (jlUSDT, JupUSD...: filtrar por tag `stable`/`lst`/`yield` y por símbolo). 26 tokens sin `holderCount`. Etiqueta `verified` es un criterio de Jupiter que puede cambiar: registrarla, no fiarse.
- Alternativas: GeckoTerminal `/networks/solana/pools?sort=h24_volume_usd_desc` solo llega a la **página 10 (200 pools)**: [V] la página 11 devuelve 401 (más páginas = plan de pago; doc: https://docs.coingecko.com/reference/top-pools-network); además es por pool, y el ranking por volumen del día se llena de pools nuevos pump con liquidez 0 (ya visto en el spike). El `megafilter` es solo de pago [V, doc]. DexScreener (60 req/min, `tokens/v1/solana/{hasta 30 direcciones}`, [V] 31 se trunca a 30 en silencio) sirve para **contrastar** liquidez/volumen/`pairCreatedAt` por pool, no para descubrir (sus listas son de perfiles/boosts = publicidad).

## 2. Sin sesgo de supervivencia: cómo

El sesgo sale de elegir la lista con datos de hoy y mirar atrás. Cura: **recoger hacia delante y guardar cada evaluación de la regla**.
1. Cada ciclo (p. ej. cada 6 h; basta 1 petición de 5 MB, o 1 por tag) se baja la lista completa de Jupiter, se aplica la **regla** (mismos umbrales siempre, preregistrados) y se **guarda la foto completa de la lista y quién pasó/quién no y por qué** (`universe_snapshots`). El universo en el instante t es lo que la regla daba en t.
2. Un token que entra y luego se hunde, sale de Jupiter o pierde el tag `verified` **no desaparece**: sigue en la tabla con su último dato y su salida se contabiliza (si no hay precio, valor 0 en paper = pérdida). Las posiciones abiertas se vigilan aunque ya no pasen la regla.
3. La línea nula `random_eligible` se saca de esa misma foto en ese instante.
4. Límite honesto [S]: Jupiter no da listas históricas; no se puede reconstruir el universo de hace un mes. Sí se puede reconstruir un universo *aproximado* con OHLCV de GeckoTerminal (gratis, histórico por pool), pero entonces la regla de liquidez histórica no se puede aplicar (OHLCV no trae reservas [V, spike]) y habría sesgo. Mejor empezar a fotografiar ya.

## 3. Coste en peticiones y muestreo para horizontes de horas

- GeckoTerminal público: **30 llamadas/min**, caché ~60 s [V: cabecera `max-age=30, s-maxage=60`; doc top-pools "Public/Keyless: 60 s"]. `tokens/multi` hasta **30 direcciones** [V: 31 → 400] y devuelve liquidez total, volumen, precio, market cap, el pool más líquido (`include=top_pools`). `pools/multi` hasta 30 pools [S: de búsqueda, no probado]. `/tokens/{a}/info` por token (429 al segundo seguido [V]).
- Presupuesto ejemplo, 100 pools vigilados: descubrimiento Jupiter 4 llamadas/día (0,5 RPS sobrado). Muestreo de pools cada 5 min con multi: 4 llamadas/5 min ≈ 0,8/min = ~3 % del límite; cada 1 min ≈ 13/min = 45 % (no recomendable). **Cada 5 min sobra para horizontes de horas** y para vigilar un stop de −10/−20 %; en monedas consolidadas no hay carrera de sub-segundo. Los 429 del recolector actual vienen de muestrear miles de pools nuevos, no de este universo.
- Pools sin actividad: no existen en este universo (regla de volumen 24 h). Se elimina el gasto en pools muertos.
- Reservas/liquidez del pool operado: salen de `pools/multi` (`reserve_in_usd`), así que el simulador sigue alimentándose del mismo `raw_json` de GeckoTerminal sin normalizador nuevo. Jupiter solo descubre y filtra.
- Relleno de huecos de precio: OHLCV de GeckoTerminal por pool (1 llamada/pool, desde la creación) [V, spike].
- Términos de uso para conservar datos: no los he podido leer (la página de términos dio 404). **Sin verificar**.

## 4. Filtros de seguridad/calidad como regla en cada momento (petición del usuario)

Aplicados sobre la foto de Jupiter (una sola petición para todos; coste marginal ≈ 0), reevaluados en cada ciclo:

| Filtro | Fuente y campo | Coste | ¿Reduce rug? | ¿Promete rentabilidad? |
|---|---|---|---|---|
| Mint authority y freeze authority desactivadas | Jupiter `audit.mintAuthorityDisabled/freezeAuthorityDisabled` o `mintAuthority/freezeAuthority`=null [V; 1.543 de 3.933 tienen mint null] | 0 | **Sí** (impide emisión infinita y congelar tu saldo) | No |
| Edad del primer pool ≥ N días | `firstPool.createdAt` [V] | 0 | Sí, parcial (el rug ocurre sobre todo en días) | No |
| Concentración de holders (top holders %) | `audit.topHoldersPercentage` [V; PENGU 37 %, TRUMP 81 %: ojo, incluye cuentas de LP/tesorería, es ruidoso] | 0 | Parcial; usar umbral laxo | No |
| Holders mínimos | `holderCount` [V; 26 sin dato] | 0 | Parcial (comunidad mínima) | No |
| `devMints` / balance del dev | `audit.devMints`, `devBalancePercentage` [V] | 0 | Sí, indicio | No |
| Liquidez mínima y estable (p. ej. liq actual ≥ L y no cae >X % entre fotos) | Jupiter `liquidity` + `stats*.liquidityChange` [V] y GeckoTerminal `reserve_in_usd` | 0 / ya en el muestreo | **Sí**: detecta retirada de liquidez; además fija el coste de ejecución | No |
| Volumen y tx consistentes N días | Jupiter solo da 24 h (`stats24h`, `numTraders`) [V]; para N días hay que **acumular nuestras fotos** (gratis, pero hay que esperar N días) o OHLCV de GeckoTerminal por día (1 llamada/pool) | 0 a 1/pool | Indirecto (filtra monedas muertas) | No |
| `organicScore`, tag `verified`/`strict` | Jupiter [V] | 0 | Parcial; es criterio propio de Jupiter, opaco | No |
| `gt_score`/honeypot/comunidad de GeckoTerminal | `/tokens/{a}/info`, `include_gt_community_data` [S: campos no inspeccionados] | 1 llamada/token, 429 fácil | Parcial | No |
| Capitalización mediana (mcap/FDV) | Jupiter `mcap` [V]; GeckoTerminal lo da null para no verificados [V] | 0 | No | No |

**Lectura:** los filtros de autoridad, edad, liquidez estable, holders y dev reducen el riesgo de rug/ilíquido (seguridad). **Ninguno** promete ventaja de rentabilidad: seleccionar monedas "seguras" mantiene la pérdida esperada ≈ coste de ida y vuelta (1–3 % según liquidez, ver spike). La rentabilidad solo puede venir de la estrategia de entrada, y eso se mide frente a la línea nula sobre el mismo universo filtrado. Algunos filtros (concentración, volumen N días) son además arbitrarios: cada umbral se fija antes de ver datos, sin barrido posterior. Todos son criba de entrada; el mismo conjunto de filtros se aplica a todas las estrategias y a `random_eligible`.

## 5. Datos del preregistro (parte datos)

Fijar a priori y fechar antes del corte:
- Fuente de universo (Jupiter) y los umbrales exactos: edad ≥ X d, liquidez token ≥ L, volumen 24 h ≥ V, exclusiones por tag (stable, lst, rwa, stocks) y por símbolo envuelto, filtros de seguridad de la tabla (qué umbrales).
- Frecuencia de foto del universo (p. ej. 6 h) y de muestreo de pools (p. ej. 5 min), y que se guardan **todas** las fotos y el motivo de exclusión.
- Un pool por token: el más líquido en el momento de la foto; si cambia, se registra el cambio.
- Qué cuenta como "token desaparecido": valor de salida 0 hasta que haya precio verificable.
- Una entrada por token y ejecución (regla existente) y cuántos días de enfriamiento entre entradas del mismo token (sin esto, 70–110 tokens × operaciones solapadas inflan la muestra).
- Mínimos de muestra: con ~100 tokens y una estrategia que dispare a pocos tokens por semana, 500 entradas en 4 semanas es dudoso; decidir si el mínimo cambia (el criterio actual no se toca, el del universo nuevo se propone) y registrar por token para IC por agrupación, no por operación.

## Recomendación

1. Descubrimiento con Jupiter `tag=verified` (+ `toporganicscore/24h` para no verificados con volumen orgánico), una lista cada 6 h, regla fija, foto completa guardada. Coste de peticiones despreciable; GeckoTerminal solo para reservas de los ~100 pools elegidos cada 5 min (~3 % del límite).
2. Filtros de seguridad de la tabla como criba, todos de coste 0 desde la misma respuesta; tratarlos como reducción de rug, no de ventaja.
3. Recoger fotos desde ya (aunque el simulador v2 no esté listo): el historial de universo no se puede reconstruir después.
4. Esperar ~100 tokens; con eso, 500 entradas en 4 semanas depende de la estrategia y probablemente exija entradas frecuentes (no lo he podido estimar).

## Lo que no sé

- Si `pools/multi` acepta 30 pools en público (no probado) y los límites reales de volumen de llamadas sostenido (solo hice pocas peticiones).
- Cuánto tiempo seguirá `api.jup.ag` sin clave a 0,5 RPS y si la `lite-api` desaparece (doc habla de retirada); conviene sacar una clave gratis (no es wallet ni trading) para 1 RPS.
- Términos de uso de Jupiter y GeckoTerminal sobre guardar datos.
- Fiabilidad de `topHoldersPercentage` (incluye LP) y de `liquidity` token-nivel de Jupiter frente a la del pool; falta compararlos con DexScreener/GeckoTerminal.
- Cuántos de los ~100 son realmente memes/meme-like y si interesan los demás.
- Entradas por semana reales: depende de la estrategia, no medido.

Fuentes: https://developers.jup.ag/docs/llms.txt, https://developers.jup.ag/docs/token-api, https://docs.coingecko.com/reference/top-pools-network, https://docs.coingecko.com/reference/pools-megafilter, https://docs.coingecko.com/reference/tokens-data-contract-addresses, https://docs.dexscreener.com/api/reference, y peticiones directas del 11-oct-2026 a api.jup.ag, api.geckoterminal.com y api.dexscreener.com (solo lectura).
