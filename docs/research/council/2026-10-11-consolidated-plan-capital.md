# Consejo 11-oct-2026, 2.ª ronda: plan de operación y capital (0,2 SOL, monedas consolidadas)

Solo paper. Marcas: [V] verificado en fuente leída o consulta en vivo hecha hoy; [S] suposición o de memoria. Todos los números de nivel son valores de partida sin calibrar, a fijar antes del corte. **Cambiar de monedas no trae por sí solo ventaja:** solo cambia el tipo de riesgo (menos rug, más ruido de precio y costes que pesan más sobre movimientos pequeños).

## A. Coste real de un swap pequeño en Solana (SOL = 109,28 USD [V, informe anterior])

| Concepto | Dato | Fuente |
|---|---|---|
| Comisión base | 5 000 lamports por firma = 0,000005 SOL (0,0005 USD); 50 % se quema, 50 % al validador | [V] https://solana.com/docs/core/fees |
| Prioridad | `ceil(precio_CU × límite_CU / 1e6)` lamports; límite por defecto 200 000 CU | [V] misma página |
| Prioridad medida hoy (RPC público, últimas 150 slots, cuenta del programa Raydium AMM v4) | mediana 1 978 µlamports/CU, p95 3 893, máx. 4 935: a 200 000 CU son 396 lamports de mediana y ~990 de máximo. Para la cuenta de Jupiter: 0. Una sola foto, mercado tranquilo | [V] `getRecentPrioritizationFees` en api.mainnet-beta.solana.com |
| Propina Jito | mínimo 1 000 lamports; propinas aterrizadas hoy: mediana 6 676 lamports (0,0000067 SOL), p95 60 287, p99 172 599 | [V] https://docs.jito.wtf/lowlatencytxnsend/ y https://bundles.jito.wtf/api/v1/bundles/tip_floor |
| Jupiter | no cobra comisión propia (solo la del DEX, ya reflejada en `outAmount`); `platformFeeBps` es opcional del integrador. El ejemplo de la documentación usa `jitoTipLamports: 1000000` (0,001 SOL) y `maxLamports: 10000000` como tope de prioridad: **sin tope propio, copiar esos ejemplos costaría 0,001 SOL = 4 % de una posición de 0,025 SOL** | [V] https://developers.jup.ag/docs/swap-api/send-swap-transaction y `/get-quote` |
| Cuenta de token (ATA), depósito de alquiler | **1 488 440 lamports = 0,001488 SOL (0,16 USD) por token nuevo.** Cuenta sin datos: 650 240 lamports (0,00065 SOL) | [V] `getMinimumBalanceForRentExemption` en vivo. Ojo: la página de docs que leí da 2 027 040 (mal sumado; 293×6 960 = 2 039 280) y es la cifra antigua; el RPC ya refleja la reducción de alquiler (resultado de búsqueda sobre SIMD-0437, https://solana.com/news/rent-reduction-deep-dive) |
| Reclamable | el depósito se recupera cerrando la cuenta (es la práctica estándar; título de https://docs.raydium.io/solana-fundamentals/rent-and-reclaimable-rent) | [S] no leí el texto |
| Comisión del pool | Raydium AMM v4 ~0,25 %; PumpSwap ~0,25 %; pools de rango varían | [S] de memoria (no pude abrir la página de comisiones de Raydium: 404). El simulador usa 0,5 % por lado: prudente |

Coste de red por swap (todo en SOL, % sobre una posición de 0,025 SOL ≈ 2,7 USD):

| Escenario | Lamports | SOL | USD | % de 0,025 SOL | % de 0,1 SOL |
|---|---|---|---|---|---|
| Barato (base + prioridad mediana) | ~5 400 | 0,0000054 | 0,0006 | 0,02 % | 0,005 % |
| Típico agresivo (prioridad 20 k + propina mediana 6,7 k) | ~32 000 | 0,000032 | 0,0035 | 0,13 % | 0,03 % |
| Caliente (prioridad 100 k + propina p95 60 k) | ~165 000 | 0,000165 | 0,018 | 0,66 % | 0,17 % |
| Estrés (prioridad 100 k + propina p99 173 k) | ~278 000 | 0,000278 | 0,030 | 1,1 % | 0,28 % |
| Supuesto actual del simulador (0,05 USD) | ~458 000 | 0,00046 | 0,05 | 1,8 % | 0,46 % |

Los escenarios caliente/estrés son combinaciones mías de percentiles medidos, no una medición conjunta [S]. Conclusión: **la comisión de red NO es el factor limitante.** El 0,05 USD del simulador ya está por encima de mi caso de estrés. Lo que sí cuesta:
1. **Depósito de la cuenta de token**: 0,0015 SOL por moneda nueva = 6 % de una posición de 0,025 SOL. Es capital inmovilizado (se recupera al cerrar la cuenta), no coste, **siempre que el operador cierre la cuenta tras salir**; si no, es un 6 % perdido por entrada. Con 4 posiciones son 0,006 SOL (3 % de la cartera) inmovilizados. Hay que modelarlo (caja bloqueada y devuelta, menos 5 000 lamports del cierre) [propuesta].
2. La comisión del pool (0,25-0,5 % por lado) y el impacto, que en pools ≥ 200 k USD con 2,7 USD de orden es despreciable.
3. MEV/sándwich: no lo puedo medir; órdenes de ~3 USD son poco rentables de sandwichear [S].

Coste total ida y vuelta, posición de 0,025 SOL: pool 1 % (supuesto del simulador) + red (0,26 % típico, 1,3 % caliente, 2,2 % estrés) = **1,3-3,2 %**, frente al ~4,7 % que el simulador actual cargaría (1 % + 0,10 USD/2,7 USD). Para los movimientos de 1-2 % por hora de esta clase de monedas, la diferencia importa.

## B. Rug (pérdida total) frente a movimiento de precio hasta el stop

Son dos riesgos distintos y deben presupuestarse por separado.

- **Movimiento de precio:** pérdida hasta el stop, con hueco. Mi medición exploratoria (OHLCV 15 min GeckoTerminal de los 6 pools que cumplían edad ≥ 14 d, liquidez ≥ 200 k USD, base no stable, en las 4 primeras páginas por volumen; ~10 días; script en el scratchpad, no versionado): desviación típica horaria **0,7 % a 8,3 %** (mediana de pools ≈ 1,7-2,5 %); peor vela de 15 min: −4 %, −8 %, −11 %, −18 %, −40 % (el −40 % es CYBERLEEK). Es decir, **sin ceros, pero con caídas del 18-40 % en 15 min en 2 de 6**. Con 5 min o más entre muestras, un stop del −10 % puede llenarse a −20 % o peor.
- **Rug / pérdida total:** en esta muestra, 0 de 6 en 10 días: no dice nada sobre la tasa (n minúsculo, universo de supervivientes). El supuesto razonable para consolidadas con filtros de edad, liquidez y transacciones consistentes es **2 % por entrada como base, con sensibilidad 0,5 % y 5 %** [S, no derivado de datos; para pools nuevos el spec usa 10 %/30 %]. Cuánto pesa: pérdida esperada por rug = 2 % × 100 % = **2 % de la posición**, es decir **del mismo orden que todos los costes de red y pool juntos**. Por eso la tasa de rug sigue siendo el supuesto que más mueve el resultado, aunque sea menor; no se puede dar por cero.
- **Cómo cambia el presupuesto de riesgo (propuesta):**
  - Pérdida de precio en presupuesto: **50 % de la posición** (hueco a través del stop), no 100 %.
  - Rug: 100 % de **una sola** posición a la vez (suponerlo independiente entre monedas es razonable si no comparten pool ni dueño; [S]); en el simulador se sortea con p = 2 % (0,5/5 % de sensibilidad).
  - Regla de una sola caída: **tamaño ≤ 15 % del capital inicial** para que un rug aislado (0,03 SOL = 15 %) no por sí solo active la parada del 20 %.

## C. Reparto de 0,2 SOL

Con el spec actual (tamaño 10 % = 0,1 SOL, parada 20 %): un solo rug (0,1 SOL = 50 % de C0) se salta la parada de largo, y con 0,1 SOL las comisiones no son problema, pero **la regla "≥ 200 × comisión de red" ya no obliga a 0,1 SOL**: con la comisión real caliente (0,00033 SOL ida y vuelta) o la del simulador (0,00092), 1 % de coste fijo exige s ≥ 0,033 o 0,092 SOL. Si se mantiene 0,05 USD, el mínimo sigue en ~0,09; si se adopta 0,0002 SOL por swap (0,022 USD: 6 veces la típica medida, sobre el caso caliente), el mínimo baja a ~0,04 con criterio 1 % o ~0,02 con criterio 2 %.

**Recomendación de reparto (0,2 SOL = C0):**
| Parámetro | Valor | En SOL |
|---|---|---|
| Tamaño por entrada | 12,5 % de C0 | **0,025 SOL** (≈ 2,7 USD) |
| Posiciones simultáneas (consecuencia, no parámetro) | hasta 4 | 0,1 SOL invertido (50 % de C0) |
| Reserva de caja | ≥ 40 % de C0 | ≥ 0,08 SOL (cubre ATA bloqueados 0,006 y comisiones) |
| Tope de liquidez | ≤ 1 % de la liquidez del pool | (con ≥ 200 k USD: no limita) |
| Comisión de red en el modelo | 0,0002 SOL por swap; sensibilidad 0,00046 | 0,0004 ida y vuelta = 1,6 % de 0,025 |
| Parada global | caída de equity ≥ 20 % | 0,04 SOL |

**Se puede repartir; "una a la vez" no hace falta.** Efecto de la parada: con stop −10 % y costes (~0,003 SOL de pérdida por stop), harían falta ~14 stops netos o un rug + varios stops para llegar a 0,04 SOL; un rug cuesta 0,025 SOL (12,5 %). La parada es de la línea de cartera; la prueba de ventaja usa entradas sin restricción de capital (como ya fija D3/E1), porque la parada, que no se resetea, puede cerrar la cartera pronto y acortar esa línea. Se declara en el informe. La parada del 20 % sigue siendo un tope de partida, no garantía: **dos rugs a la vez (0,05 SOL = 25 %) la saltan.**

Qué cambia respecto al spec: tamaño 10 % → 12,5 % (aquí no es mejor por sí mismo: sale de que un rug no supere ~15 %); el presupuesto de riesgo cuenta 50 % de hueco + un rug (no 100 % de todas); depósito de ATA como caja bloqueada; comisión de red 0,0002 SOL/swap en vez de 0,05 USD, con sensibilidad al valor antiguo. Se aplica por igual a todas las estrategias y a `random_eligible`, y se fecha antes del corte.

## D. Plan de salida y horizonte para consolidadas

Escala medida: desviación horaria típica ≈ 2 % → ~10 % en 24 h (raíz de 24, aproximación [S]). Con el plan del spec (stop −20 %, parcial +50 %, techo +300 %, 30 min) en estas monedas: horizonte de 30 min = 2 velas; mi simulación sobre las 6 series dio **0 % de stops y 0 % de objetivos a 2 h** (el stop −20 % solo salta con caídas tipo rug; +50 % casi nunca ocurre; 24 h: stop 2 %, objetivo +50 % 6 %, ya dominado por un único pumper). El plan de D2 sería prácticamente "comprar y esperar al tiempo máximo": no mide la estrategia.

Propuesta (valores a fijar a priori, derivados de la escala de 1 día, no optimizados; las medias de mi simulación, positivas por un pumper y con ventanas solapadas, **no son evidencia** y no las uso para elegir):
| Nivel | Nuevas (spec) | Consolidadas |
|---|---|---|
| Stop | −20 % | **−10 %** (≈ 1 desviación diaria; nunca llenado mejor que su nivel) |
| Parcial | 50 % al +50 % | **50 % al +15 %** (≈ 1,5 desviaciones diarias; el coste de 1,3-3 % deja de ser el grueso) |
| Resto | trailing 25 % + break-even | **trailing 10 %** bajo el máximo observado, stop a break-even |
| Techo | +300 % | **+50 %** |
| Tiempo máx. | 30 min / 2 h | **24 h; 48 h si ya hubo parcial** |
Muestreo: 5 min para decidir; al aprobar el tiempo máximo de 24 h, 300 s es suficiente. Un stop −10 % con muestreo de 300 s tendrá huecos; fills a `min(precio siguiente, nivel del stop)` como ya propone el plan de operación.

## E. ¿Entradas por semana y 500 en 4 semanas?

- **Restricción dura:** CLAUDE.md fija "una entrada por pool y ejecución". Con un universo consolidado pequeño (estricto: 6 pools en 80 vistos, 20 en 175 según el spike; entre 10-40 monedas), **el máximo total sería 10-40 entradas, nunca 500.** Hay que permitir reentrada tras salida con enfriamiento (propongo 24 h, igual para todas), y fecharlo.
- Estimación [S, a partir del backtest exploratorio de 441 señales de ruptura en 15 pools y ~10 días con ventanas solapadas]: con enfriamiento de 24 h, 15-40 pools, entradas posibles ≈ 0,3-1 por pool y día → **~30-150 por semana** para la nula (que entra siempre que puede), y bastantes menos para una estrategia con señal selectiva (**~10-60 por semana**). 500 entradas: **~4 semanas solo si el universo ronda las 40 monedas o más y la estrategia es poco selectiva; con señales selectivas, 8-20 semanas.**
- Aunque se alcancen 500, **no son 500 observaciones independientes**: las monedas se mueven juntas y el mismo pool reentra. El bootstrap por bloques de día (D5) con 28 bloques en 4 semanas da muy poca potencia. Un mercado de memecoins entero que cae un día arrastra a todas.
- Propuesta: no cambiar los criterios go/no-go (no se puede); para este universo, que el preregistro nuevo diga que **500 entradas Y 4 semanas son condición mínima, y si a las 4 semanas no se llega, el resultado es "seguir recogiendo", no se estira ni se baja el umbral.** Ampliar el universo (liquidez ≥ 100 k, edad ≥ 14 d, regla por snapshot) es lo que más entradas da; pero reintroduce monedas más finas (más rug).

## Recomendación

1. 0,2 SOL funciona repartido: 0,025 SOL por entrada, hasta 4 abiertas, caja ≥ 0,08 SOL, parada en 0,16 SOL. La red cuesta 0,02-1 % de una posición, no es el cuello de botella; el cuello son el rug (2 % por entrada de pérdida esperada, supuesto no medido) y el depósito de las cuentas de token (0,0015 SOL por moneda, recuperable si se cierra).
2. Presupuesto de riesgo: 50 % de hueco por posición más un rug aislado al 100 %; tamaño ≤ 15 % de C0.
3. Modelo de comisión: 0,0002 SOL por swap (sensibilidad 0,00046) + 0,5 % de pool por lado; ATA como caja bloqueada.
4. Plan común: stop −10 %, parcial 50 % al +15 %, trailing 10 %, techo +50 %, 24 h/48 h; reentrada tras 24 h; rug 2 % (0,5/5 % de sensibilidad).
5. Objetivo de 500 entradas/4 semanas: improbable con señales selectivas; fijar de antemano que no llegar es "seguir recogiendo".

## Lo que no sé
- La tasa real de rug en este universo (el 2 % es suposición), ni la de MEV.
- Si el depósito del ATA se recupera siempre (Token-2022 y cuentas con extensiones: no verifiqué), ni la comisión de pool exacta (no leí la página de Raydium).
- La prioridad típica en horas de mucha congestión (mi foto es de un domingo tranquilo, una sola muestra).
- Si la escala de volatilidad (6 pools, 10 días, con supervivencia) vale para el universo real; los niveles −10/+15/10/+50/24 h son puntos de partida.
- El número de pools que da la regla "aplicada en cada momento": depende de la regla de universo (otro miembro del consejo).
