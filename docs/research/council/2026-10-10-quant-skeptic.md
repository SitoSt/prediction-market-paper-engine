# Cuantitativo escéptico: pieza 1 (rastreador de carteras), 2026-10-10

Estado: protocolo propuesto, sin datos. V = verificado en fuente pública (con las limitaciones indicadas); S = supuesto mío.

## 1. Sesgos y preregistro
Sesgos que invalidan "seguir carteras buenas":
- Selección por beneficio pasado: elegir a mano tras ver operaciones ganadoras es regresión a la media garantizada (ganadores de una muestra de miles de carteras son en gran parte suerte).
- Supervivencia: solo se ven carteras que siguen activas; las que se quemaron o rotaron desaparecen.
- Look-ahead: usar el beneficio de la operación para decidir que la cartera es "buena" y luego medir esa misma operación.
- Wash/sybil: carteras que se auto-negocian o duplican para inflar PnL.
- Insiders/snipers: el deployer financia carteras que compran en el mismo bloque con éxito alto; son inseguibles por latencia (V, ver 4).
- Carteras que venden a sus seguidores: la cartera "buena" es la liquidez de salida de quien la copia (conflicto de agencia; a veces es su negocio).

Protocolo (al estilo memecoin-go-no-go.md; no se ajusta tras ver datos; cambios = commit aparte previo):
1. Congelación: lista de N>=30 carteras en un fichero versionado con hash y fecha T0. Elegidas a mano, pero se registra el criterio y la fecha de selección. Se guarda también cuántas carteras se miraron y descartaron (denominador de selección).
2. Ventana de evaluación: solo operaciones con block_time > T0 + 24 h; mínimo 4 semanas y más de un régimen. Nada anterior a T0 cuenta como evidencia.
3. Exclusiones fijadas antes: compras en el mismo slot/bloque de creación del pool, wallets financiadas por el deployer (grafo de transferencias de SOL a 2 saltos), pools sin liquidez simulable.
4. Eventos: una compra por (cartera, token); primera compra tras >=24 h sin posición. Unidad de análisis efectiva = token (cluster), no operación.
5. Línea nula (ver 2) y comparación pareada.
6. Parada: pasadas 4 semanas con >=400 eventos efectivos se evalúa una sola vez; si <200 eventos a las 8 semanas, resultado "no concluyente".
7. Go para pieza 2 solo si: ventaja neta media a +30 s y +2 min > 0 con IC95 bootstrap por clusters de token que excluye 0 frente a la nula, positiva en cada mitad temporal, y sin depender del 5 % superior de eventos ni de una sola cartera (>25 % de eventos).

## 2. Métrica
- Precio de referencia del líder P0 = precio de ejecución de su swap (en la pool, en SOL, mid post-swap).
- Deriva(h) = P(t_L+h)/P0 − 1, con P(t_L+h) = precio en que una orden nuestra de 5 $ se ejecutaría (profundidad real/curva de la pool, con el slippage de nuestro ticket), h = latencia de copia realista. Medir la latencia observada de detección (cuándo vemos la tx) por separado, es el mínimo posible de h.
- Ventaja de copiar(h, H) = retorno de comprar a P(t_L+h) y vender a P(t_L+h+H) con H fijo (5 min, 1 h) menos coste ida y vuelta (2,5 % supuesto, y el real con slippage). Reportar también la deriva sola (coste de la latencia) a +5 s, +30 s, +2 min, +1 h.
- Nula A (principal): misma moneda, mismos horarios +/- instantes aleatorios (30 muestras por evento, mismo h y H), sin seguir a nadie. Nula B: cartera aleatoria con las mismas características (edad de la pool, liquidez) que compró ese día. La ventaja real es el diferencial frente a A y B; la A aísla "la cartera sabe algo" de "el token estaba subiendo".
- Tamaño de muestra (S: desviación típica de retorno a h: 5 % a 30 s, 10 % a 2 min, 35 % a 1 h; potencia 80 %, alfa 5 %, n = 7,85 (s/d)^2): detectar d = 1 % a 30 s -> ~200 eventos; d = 2 % a 2 min -> ~200; d = 5 % a 1 h -> ~385. Con efecto de diseño 2 (colas gordas, clustering por token) -> 400-800 eventos de >=150 tokens distintos y >=30 carteras. Con colas gordas el bootstrap por clusters es obligatorio. Como el coste es 2-4 %, una ventaja bruta menor de ~3 % no es explotable aunque sea significativa.

## 3. Descartar la idea en la fase histórica barata
Descartar si, sobre >=400 eventos post-congelación:
- Deriva mediana a +30 s > 1,5 % y a +2 min > 3 % (el precio ya se movió más de lo que cubre el coste) Y la ventaja bruta a +30 s frente a la nula A < 2,5 %.
- Ventaja neta a +30 s y +2 min <= 0 con límite superior del IC95 < +1 %.
- Más del 40 % de los eventos son de carteras excluibles como insider/sybil o sin pool simulable.
- Concentración: quitando el 5 % mejor deja de ser positivo, o una cartera >25 % del PnL.
- Latencia de detección mediana > 2 s con la infraestructura gratuita (RPC público) y el efecto desaparece a +2 min: no vale construir tiempo real.
- Decaimiento: el rendimiento de las carteras en la ventana posterior a T0 es <50 % del anterior (regresión a la media) sin ventaja sobre la nula.

## 4. Evidencia pública (V = lo leído en el resumen de la búsqueda; no abrí los textos completos)
- Sólida-ish (análisis on-chain): Pine Analytics, "Exit Liquidity Machines" https://pineanalytics.substack.com/p/exit-liquidity-machines : deployers financian snipers que compran en el bloque de lanzamiento (>15.000 lanzamientos, ~4.600 snipers, 87 % de snipes rentables). Respalda que los "mejores" son inseguibles. No verifiqué la metodología.
- Rentabilidad general de pump.fun (cifras de prensa de cripto, de fuentes de datos): >60 % de direcciones con pérdidas acumuladas; 30,1 % de carteras rentables en jun-2025, 56,8-73,3 % en feb-abr 2026. https://beincrypto.com/pump-fun-trading-data-majority-lose-money/ ; https://www.coingecko.com/research/publications/pump-fun-traders-are-making-a-comeback ; https://dailycoin.com/pump-funs-harsh-truth-most-users-face-losses/ . Sirven como base, no sobre copy trading.
- Caso de insiders: 15 carteras ganaron >20 M$ en Focai (Cointelegraph, citado vía TradingView) , ejemplo de que el beneficio visible puede ser info privilegiada.
- Marketing/guías (no evidencia): https://madeonsol.com/blog/how-to-copy-trade-on-solana , https://cryptotrading-signals.beehiiv.com/p/how-to-copy-trade-profitably-on-gmgn : umbrales (win rate 55 %, profit factor 1,5) sin muestra ni coste neto; incluso admiten que "el precio ya no existe" al copiar.
- No encontré estudio revisado por pares ni análisis independiente con latencia y costes netos de copy trading en Solana. Ausencia de evidencia, no evidencia de ausencia; el prior sensato es negativo.

Supuestos no verificados: desviaciones típicas, costes 2,5 %, 0,05 $/tx, DEX 0,5 %, y latencia alcanzable con RPC gratuito.
