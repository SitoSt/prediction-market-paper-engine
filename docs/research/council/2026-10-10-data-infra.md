# Rastreador de carteras Solana: infraestructura de datos (2026-10-10)

Leyenda: [V] verificado en doc oficial (la herramienta de lectura resume, no cita literal); [S] supuesto/no verificado.

## Veredicto: VIABLE GRATIS CON SALVEDADES para N=20 (observar + decodificar). La latencia de copia solo es medible de forma aproximada en gratis.

## 1. Vigilancia en directo (plan gratis)
| Proveedor | Límite gratis | Sirve para N~20 |
|---|---|---|
| RPC público Solana | 100 req/10 s, 40 conexiones, 100 MB/30 s por IP; "no apto para producción" [V] https://solana.com/docs/references/clusters | Frágil; solo pruebas |
| `logsSubscribe` mentions | Solo UNA dirección por suscripción; otra => Invalid params [V] https://solana.com/docs/rpc/websocket/logssubscribe. Hay commitment processed/confirmed/finalized (defecto finalized) | 20 suscripciones (1 por cartera) [S: tope de suscripciones por conexión no verificado] |
| Helius free | 1M créditos/mes, RPC 10 req/s, DAS/Enhanced 2 req/s [V] https://www.helius.dev/docs/billing/rate-limits.md. WS estándar (logs/program/signatureSubscribe) en todos los planes, 2 créditos/0,1 MB; `transactionSubscribe` (enhanced WS) solo Developer+ (49 $) [V] https://www.helius.dev/docs/enhanced-websockets. Webhooks: 5 en free [V rate-limits], 1 crédito/evento, 100 créditos por alta/edición [V] https://www.helius.dev/docs/webhooks | SÍ vía WS estándar + getTransaction, o 1 webhook con las 20 direcciones [S: máx. direcciones/webhook y si free puede usar webhooks Enhanced no verificado] |
| Chainstack Developer | 3M RU/mes, 25 RPS, WebSockets sí, sin Yellowstone gRPC [V] https://chainstack.com/pricing/ | Posible (WS) |
| Alchemy Free | 30M CU/mes, 15 req/s, 5 webhooks [V] https://www.alchemy.com/pricing ; soporte Solana WS/webhooks [S] | Posible [S] |
| Solana Tracker | Free 2.500 req/mes, 3 req/s, sin Datastream WS [V] https://www.solanatracker.io/data-api | No |
| Bitquery | 10.000 puntos 1.er mes; WS incluido solo en planes de pago [V] https://docs.bitquery.io/docs/ide/points/ | No |
| QuickNode, Triton, Shyft, Birdeye | Páginas no legibles/404 | Sin verificar |

## 2. Decodificar un swap
- `getTransaction` (jsonParsed, maxSupportedTransactionVersion=0): meta.preTokenBalances/postTokenBalances dan el delta por token y cartera [V] https://solana.com/docs/rpc/http/gettransaction. 1 crédito en Helius [V] https://www.helius.dev/docs/billing/credits.md. DEX/pool: salir de program IDs/cuentas de instrucciones (propio trabajo; Jupiter enruta por varios pools).
- Enhanced Transactions de Helius: 100 créditos/petición y "en modo mantenimiento" [V credits]; 2 req/s en free. No compensa: 100x más caro. Decodificar uno mismo con balances.
- Importe en SOL/USD: delta de lamports de la cartera + wSOL; precio de referencia aparte.

## 3. Histórico por cartera (~500 swaps)
getSignaturesForAddress (1 crédito, hasta 1000 firmas/llamada [S, de memoria]) + 500 getTransaction (1 crédito c/u; batch hasta 100 por petición [V rate-limits]) = ~502-520 créditos/cartera. 20 carteras = ~10.000 créditos (~1% del 1M gratis); a 10 req/s, ~1 min por cartera. Si la cartera tiene muchas tx no-swap, multiplicar por 2-5: sigue holgado. `getTransactionsForAddress` (10 créditos/100 tx completas) [V credits]; exigencia de plan de pago no confirmada para esa llamada (sí para getTransfersByAddress) -> innecesaria.
Tiempo real: ~20 carteras x 200 tx/día = 4.000 getTransaction/día = ~120k créditos/mes (+ webhooks 1 crédito/evento). Cabe en gratis.

## 4. Latencia
- Helius: WS "hasta 200 ms más rápido que WS Agave"; ~400 ms procesado, ~2-3 s confirmado, 15-30 s finalizado [V enhanced-websockets; es marketing de Helius, sin metodología].
- Gratis: se suma getTransaction (1 viaje RPC, orden de 100 ms-1 s [S]) y posible limit rate 10 req/s. Para medir "precio entre la op de la cartera y cuando podríamos copiar" basta timestamp de recepción propio vs blockTime/slot; el resolución real será ~0,5-3 s. gRPC (Yellowstone/LaserStream) solo de pago (Chainstack Growth 49 $, Helius Business 499 $) [V].
- Latencia de plan de pago frente a gratis: sin cifras oficiales comparables [S].

## 5. Términos
Helius: el cliente conserva sus datos; prohíbe revender/redistribuir el servicio a terceros; no trata explícitamente guardar respuestas localmente [V https://www.helius.dev/terms-of-service]. Guardado local para uso interno de investigación parece permitido [S]; no redistribuir. Solana pública, Alchemy, Chainstack: ToS no leídos [sin verificar].

## Sin verificar
Máx. direcciones por webhook y webhooks en free; tope de suscripciones WS por conexión; si getTransactionsForAddress está bloqueado en free; QuickNode/Triton/Shyft/Birdeye; latencias reales (medirlas con una prueba de 24 h); ToS de Alchemy/Chainstack; firmas/llamada en getSignaturesForAddress; informe previo sobre Dune/Old Faithful (no investigado aquí).
