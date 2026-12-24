# Preregistro v2 del operador de meme coins: criterios go/no-go

> **Aprobado por el responsable el 24-dic-2026.** Vale desde su **commit fechado**. Sustituye al borrador del 12-oct, que nunca se confirmó.

Estos criterios se fijan **antes** de tener datos del corte v2 y no se ajustan después de verlos. Cambiar cualquier valor tras el commit exige una **versión nueva (v3) y un corte nuevo**; los datos anteriores pasan a ser exploratorios. Sustituye a `memecoin-go-no-go.md` (V1) para el operador v2; ese fichero y `agent-loop-preregistration.md` no se tocan.

Solo paper: sin claves, firmas ni órdenes reales. **«No concluyente», «insuficiente» y «no-go» son resultados válidos y los más probables.** Ninguna estrategia se da por rentable. Un «go» **solo autoriza a repetir la prueba con un corte nuevo**; nunca es una recomendación de operar ni abre una fase con dinero real.

Origen: propuesta de un consejo de tres agentes (estadística, mercado y protocolo) del 24-dic-2026. No se miró ningún dato grabado; las simulaciones usan operaciones inventadas. Lo que es juicio y no medida se marca con [J].

## 1. Qué se evalúa

- Dos estrategias, cada una con su veredicto: **`breakout_24h`** (ruptura de 24 h, versión 1) y **`dip_reversion`** (reversión tras caída, versión 1).
- Cada una se compara con su **línea nula emparejada**: 20 «sombras» por señal (sección 5).
- Se evalúa **fuera de línea** con `prediction-engine memecoin evaluate`, sobre una copia `.backup` de la base.
- **No deciden:** la nula con cartera `random_eligible_v2`, `no_trade` (debe seguir exactamente en 0,2 SOL; si no, hay un fallo de contabilidad y la evaluación se detiene) y las carteras vivas de 0,2 SOL.
- El resultado vale solo para entradas de **0,025 SOL**. No dice nada de tamaños mayores.
- Cualquier estrategia o umbral de señal nuevo obliga a v3 y corte nuevo.

## 2. Corte, ventana y una sola apertura

- **Corte** = lo más tardío entre el arranque del operador v2 en el servidor (`operator_runs.started_at`) y el commit fechado de este fichero. Solo cuentan las señales posteriores. Las filas anteriores solo pueden servir para el calentamiento.
- **Revisión semanal a ciegas** (`--stage check`), desde la semana 8: solo se miran recuentos, cobertura, exclusiones y el MDE, que sale únicamente de las sombras. La salud del proceso se mira aparte, con `operator-status`. **Nunca** los retornos de las señales, ni las ganancias de las carteras vivas.
- **Apertura** (`--stage open`): los retornos de las señales se abren **una sola vez**, para las dos estrategias a la vez, en la primera revisión en que ambas cumplan la muestra mínima y el MDE y las señales cuadren con las del operador, o en la **semana 26** aunque no los cumplan [J]. No se adelanta ni se prorroga.
- En la semana 26, la estrategia sin muestra se cierra como «insuficiente» y la que supere el MDE, como «no concluyente». Es definitivo para esta versión.
- `--from` = corte. `--to` = fecha de la revisión. Cada revisión usa una copia `.backup` hecha después de `--to`, y se registra su sha256. Una revisión no ordena abrir si la última fila de la copia es más de 24 h anterior a `--to`, salvo en la semana 26, cuyo `--to` es exactamente corte + 182 días. La apertura usa **la misma copia, el mismo rango y el mismo commit** que la revisión que la ordenó; el comando rechaza cualquier otra cosa.
- **Solo vale el primer informe completo.** El comando apunta la apertura en el directorio de datos antes de calcular nada; se abre siempre desde el mismo equipo, para que esa marca sirva. Se repite únicamente si el proceso falló sin escribir informe, con la misma copia, el mismo commit y los mismos argumentos.
- **Fallo del evaluador descubierto antes de abrir:** se corrige y se repite la revisión a ciegas; no mueve el corte.
- **Fallo del evaluador descubierto tras abrir:** el veredicto se anula, no se corrige. Corrección, v3 y corte nuevo.
- **Cambio en señales, salidas, costes, semilla o criterios tras el corte:** v3 y corte nuevo. Un arreglo que no los toque (por ejemplo, del despliegue) se anota con fecha y no mueve el corte.
- El `--run-id` es obligatorio. Las opciones del evaluador son las de la sección 14, sin variantes.
- Semilla: **20261012** (valor arbitrario). Es `v2_null_seed` del operador y la semilla de las sombras y los remuestreos.

## 3. Universo y reglas del feed que se congelan (sin cambiar el código del feed)

| Punto | Regla |
|---|---|
| Universo | foto vigente del universo consolidado; liquidez mínima 50 000 USD; titulares mínimos 1 000 [S], desconocido = se excluye; `holder_count` se guarda siempre; filtro de concentración solo si Jupiter da un campo fiable, si no, no se inventa |
| Pin | un pool único por moneda, elegido por CoinGecko, nunca se reasigna; el cambio de pool solo se registra (`pool_changed`) |
| Ventanas | solo `h24` está garantizada; `m5`, `h1`, `h6` son solo diagnóstico |
| Pool degradado | no se implementa ni como regla ni como diagnóstico |
| Cobertura diaria | un día cuenta con cobertura ≥ 90 % en `feed_coverage` (fila fresca a 600 s); las señales de un día con menos, sin fila o con `expected = 0` **se excluyen de todas las pruebas que deciden**, no se reponen y se cuentan (`low_coverage`, `no_coverage_row`); se publica la sensibilidad que lo incluye |
| Moneda sin precio | vale 0 |
| Una fila de la serie | cuenta solo si la moneda está en el universo en ese instante; por (pool, slot) cuenta solo la primera fila en orden de inserción |

## 4. Señales (A2)

Rejilla fija de 300 s por moneda (mint); por (mint, slot) cuenta solo el primer snapshot emitido. Disparo solo en el cruce (falso o desconocido a verdadero); si el motor rechaza, la señal se pierde. Precio en USD (el precio en SOL se registra como diagnóstico).

- **Calentamiento por cobertura** (las tres a la vez): algún slot observado en el ancla (slots s−300 a s−288), **≥ 260 de 288** slots observados en [s−288, s−1] y **ningún hueco de más de 12 slots (60 min)**.
- **Ruptura 24 h:** `P_s ≥ 1,02 × M_s`, con `M_s` el máximo de los precios de los slots [s−288, s−1] de esa moneda. El 2 % sale del coste, no de datos. Es un disparador, no un objetivo de ganancia.
- **Reversión:** `P_s ≤ 0,9 × P_{s−12}` (caída de al menos 10 % en 12 slots = 60 min) y `liquidez_s ≥ 0,5 × liquidez_{s−12}` (si no, es retirada de liquidez).
- `signal_id = "<estrategia>|<mint>|<slot>"`. Las señales las genera el código real de las estrategias, sin reimplementarlas, y se concilian con las que registró el operador (`signal_id` y `record_json` de todas; la deriva de versión o de ajustes del operador solo avisa, y hay que corregirla antes de abrir).

## 5. Sombras (línea nula emparejada)

- Por cada señal en el slot s: **K = 20** monedas de la foto del universo vigente en el instante de la decisión, con el mismo calentamiento en s y dato en s, sin la moneda de la señal y sin reemplazo. Orden por `sha256(semilla|"shadow-v2"|estrategia|mint_señal|slot|mint_candidata)` en hexadecimal (el mint desempata); se toman las 20 primeras.
- Menos de **10** candidatas: la señal es `thin_universe` y se excluye (contada).
- La elección se aplaza hasta justo antes del primer evento con slot ≥ s+1, y no depende del orden de llegada dentro del slot. Las filas que llegan tras resolverse su slot se cuentan.
- Las sombras no se bloquean (son contrafactuales sueltos); los solapes entre días los recoge el error estándar de la sección 11.

## 6. Plan de salida y simulación de la posición

Igual para la señal y para cada sombra, con las funciones del motor (`plan.py`, `simulator.py`):

- **Entrada** en el primer dato del pool en el slot s+1 con instante ≥ decisión + 5 s de latencia (≈ 300 s tras la señal; en vivo serían ≈ 30 s: los retornos fuera de línea **no son** los del operador). Se rechaza si el dato llega más de 600 s tras lo debido (`no_snapshot_after_latency`), si el precio supera en más de 5 % al de decisión (`price_deviation`), por deslizamiento > 15 %, por tope de liquidez (tamaño > 1 % de la liquidez de la fila de decisión) o sin tasa SOL/USD válida.
- **Tamaño** 0,025 SOL por entrada; capital de referencia 0,2 SOL (solo para las carteras vivas).
- **Costes:** comisión DEX 0,5 % en compra y venta; comisión de red 0,0002 SOL por operación; impacto del modelo de pool constante del simulador; depósito de cuenta 0,00149 SOL.
- **Salidas** (evaluadas en la primera fila de cada slot): stop de **−10 %**; **parcial de la mitad al +15 %**, tras lo cual el stop pasa a break-even y rige un trailing de **10 %** desde el máximo; **tope de +50 %**; plazo máximo **24 h** (**48 h** tras el parcial). El plan se construye con el precio del quote (neto de comisión) y arranca con el precio del snapshot. Los stops con tope por nivel replican `min(ingreso, cantidad × nivel × (1 − comisión))`.
- No modela caja, riesgo ni parada del 20 %; cada par es independiente. Una moneda no se re-entra hasta 24 h después de su salida (enfriamiento por moneda).

## 7. Unidad de retorno

- **En SOL por entrada:** `ret = pnl_sol / tamaño_sol`, con `pnl_sol = Σ ventas(usd_neto / tasa de esa venta) − nº_ventas × red_SOL − tamaño − red_SOL`. `usd_neto` sale del quote; nunca se reconstruye el bruto sumando la comisión. Denominador = tamaño de la compra.
- **Depósito de cuenta:** se recupera en un cierre normal; **se pierde** con rug o moneda muerta: `ret = −(tamaño + red + depósito) / tamaño`.
- La versión en USD se publica solo como información.

## 8. Riesgo supuesto de pérdida total

- No se sortea. A cada entrada, de señal o de sombra, se le aplica el **valor esperado**: `ret_ajustado = (1 − p) × ret + p × pérdida_total`, con `pérdida_total` de la sección 7. Un sorteo solo añadiría ruido y dependencia de la semilla.
- **Decide p = 2 % por operación.** Se publican, sin decidir, 0,5 %, 1 % y 5 %.
- Es una **suposición** [J]. La única referencia encontrada, y es floja, apunta a un 0,3–0,5 % diario para tokens con más de 50 000 USD de liquidez. Las caídas reales de la serie ya están en los retornos, así que el 2 % se suma a ellas a propósito, como margen.
- Se publica siempre la **tasa de equilibrio**: la p con la que la media neta sería 0. Si un «go» tiene una tasa de equilibrio menor del 5 %, se etiqueta **«go frágil»**.

## 9. Bloqueo, validez del par y censura

- **Bloqueo:** tras una entrada, esa moneda queda bloqueada **para esa estrategia** hasta su salida + 24 h. Las señales de ese intervalo se descartan y se cuentan (`locked`). Orden: `(decided_at, signal_id)`.
- **La unidad es la señal.** Señal sin ejecución → par excluido y contado por motivo. Sombra rechazada o sin dato: sale de la media y no se repone.
- Par válido con **≥ 10 de 20** sombras válidas; si no, excluido (`too_few_shadows`).
- **Censura:** solo cuentan entradas con `entrada ≤ fin de datos − 48 h`, en ambos brazos.
- `price_deviation > 5 %` elimina señales que siguen subiendo y sesga contra la ruptura; se registra.

## 10. Posiciones no vistas (misma regla en ambos brazos)

No hay estado de vigilancia para sombras ni para señales sin cartera, así que se resuelve solo con la serie en universo:

- Si el siguiente dato llega con un hueco **menor de 288 slots (86 400 s)**: se procesa normal, sin recargo; un stop con gap se vende al precio de ese dato (con tope por nivel).
- Con **288 slots** o más sin dato, o al acabar el rango, la liquidez es **sana** si la del último dato es ≥ 50 % de la de entrada **y** ≥ 50 000 USD **y** el impacto de venta es ≤ 15 %.
  - Sana: cierre al último precio × (1 − **30 %**) con el tope del quote de venta; el depósito se recupera (marca `unseen_surcharge`).
  - No sana: pérdida total y depósito perdido (`unseen_total_loss`).
- **Deciden dos tratamientos:** el recargo del 30 % y la pérdida total de todas las no vistas (regla 5 de la sección 12). El recargo 0 % y excluirlas solo informan.
- Si más del **5 %** de las entradas de señal acaban no vistas, el veredicto es «no concluyente» [J].
- Limitación declarada: con la serie, migración de pool y pérdida de par en DexScreener no se distinguen de un rug lento, y una moneda muerta puede dejar una última fila de aspecto sano. Por eso la pérdida total también decide.

## 11. Estadística

- **Retorno neto** de la señal: el de la sección 7 con el ajuste de la sección 8. **Diferencia emparejada** = retorno neto de la señal − media de los de sus sombras válidas.
- **Límite inferior t por días:** bloque = día UTC del slot de la señal; estimación `Σ valores / nº de entradas`; error estándar linealizado entre días, al que se suma la covarianza entre días consecutivos cuando es positiva (las posiciones duran hasta 48 h y dos días vecinos comparten mercado) y nunca se resta; t con (días − 1) grados de libertad.
- **Nivel: 1,25 % a una cola** por estrategia (2,5 % repartido entre dos estrategias, **Bonferroni**). No se reparte más entre pruebas, porque un «go» exige pasarlas todas.
- El bootstrap por días (10 000 remuestreos, percentiles 1,25–98,75) se publica como control y no decide.
- **MDE (efecto mínimo detectable):** por estrategia, sobre el **retorno neto**, con la primera sombra válida de cada señal: `MDE = 3,1 × error estándar por días`. Límite: **3 puntos porcentuales**. Si se supera, se sigue recogiendo hasta la semana 26. Si falta el MDE, «no concluyente».
- El MDE puede quedarse corto si las señales de un mismo día se mueven juntas más que las sombras.

## 12. Qué decide

**Muestra mínima**, por estrategia: ≥ **8 semanas** desde el corte, ≥ **500** entradas válidas, ≥ **40 días** con entradas, ≥ **30 tokens** distintos y ninguno con más del 10 % de las entradas.

**«Go»** exige las cinco reglas a la vez:

| # | Regla | Qué fallo evita |
|---|---|---|
| 1 | Límite inferior t de la **diferencia emparejada** > 0 | confundir la subida del mercado con la señal |
| 2 | Límite inferior t del **retorno neto** > 0 | ganar a las sombras y aun así perder dinero |
| 3 | Media neta > 0 en **cada mitad** del periodo (partido por la mediana del slot, igual nº de entradas) | una ventaja que ya se ha apagado |
| 4 | Media neta > 0 **quitando el token que más aporta** | que todo dependa de una moneda |
| 5 | Media neta > 0 con **costes ×1,5**, y también con **pérdida total en todas las no vistas** (por separado) | supuestos demasiado amables |

El coste ×1,5 multiplica comisión DEX, comisión de red e impacto; no el depósito, el recargo ni el riesgo supuesto.

**Orden de los veredictos** (gana el primero que se cumpla, por estrategia):

1. `unreconciled`: las señales no cuadran exactamente con las que registró el operador.
2. «Sesgado»: las tasas de exclusión de señal y sombras difieren más de 10 puntos. No permite un «go».
3. «Insuficiente»: falta muestra mínima.
4. «No concluyente»: MDE > 3 puntos o ausente, o más del 5 % de no vistas.
5. «No-go»: falla cualquiera de las cinco reglas.
6. «Go» (o «go frágil»): se cumplen todas.

## 13. Qué se publica y no decide

- Hash de la copia, commit del código, rango de datos, versiones, ajustes, semilla y recuentos por motivo.
- Riesgo supuesto de 0,5 %, 1 % y 5 %, y tasa de equilibrio.
- Costes ×2 y comisión de red de 0,001 SOL.
- Pérdidas totales reales y no vistas **por brazo**. Si las señales sufren más que las sombras, hay que destacarlo, sobre todo en la reversión.
- Media sin el mejor 5 % de entradas; cuota máxima de un token y de un día en las diferencias positivas.
- Sin bloqueo; «no operado = 0»; días de baja cobertura incluidos; terciles de liquidez y de volatilidad; retornos en USD; bootstrap.

Ninguna de estas cifras puede convertir un «no-go» en «go».

**Límites conocidos:** la entrada es a ≈ 300 s de la señal, frente a ≈ 30 s en vivo, y las salidas se miran una vez por slot. No hay efectos de cartera. El 2 % es supuesto: si el riesgo oculto real fuese del 5 %, una estrategia perdedora podría pasar. Dos o seis meses pueden ser un solo régimen de mercado; por eso un «go» solo autoriza a repetir la prueba.

**No cuenta como evidencia:** pruebas de humo, datos anteriores al corte, cualquier resultado fuera de la apertura única, ni repetir con otra semilla, fechas u opciones.

## 14. Valores congelados

Es lo que debe comprobar `tests/test_prereg_v2_values.py` contra el código. Si un valor cambia, este documento necesita v3 y corte nuevo.

| Clave | Valor |
|---|---|
| `semilla` | 20261012 |
| `k_sombras` | 20 |
| `min_candidatas` | 10 |
| `min_sombras_validas` | 10 |
| `slot_segundos` | 300 |
| `ventana_slots` | 288 |
| `min_observados` | 260 |
| `max_hueco_slots` | 12 |
| `ancla_slots` | 12 |
| `ruptura_factor` | 1.02 |
| `reversion_factor` | 0.9 |
| `reversion_slots` | 12 |
| `reversion_liquidez_minima` | 0.5 |
| `nula_probabilidad_inversa` | 2016 |
| `plan_stop_pct` | 10 |
| `plan_partial_at_pct` | 15 |
| `plan_partial_fraction` | 0.5 |
| `plan_trailing_pct` | 10 |
| `plan_cap_pct` | 50 |
| `plan_max_hold_seconds` | 86400 |
| `plan_max_hold_after_partial_seconds` | 172800 |
| `reentry_cooldown_seconds` | 86400 |
| `entry_size_sol` | 0.025 |
| `capital_sol` | 0.2 |
| `account_deposit_sol` | 0.00149 |
| `network_fee_sol` | 0.0002 |
| `dex_fee_rate` | 0.005 |
| `latency_seconds` | 5 |
| `max_slippage` | 0.15 |
| `entry_max_price_deviation` | 0.05 |
| `max_size_liquidity_fraction` | 0.01 |
| `operator_rug_rate` | 0.02 |
| `universe_min_liquidity_usd` | 50000 |
| `reference_max_age_seconds` | 900 |
| `coverage_max_age_seconds` | 600 |
| `dense_sample_seconds` | 60 |
| `sparse_sample_seconds` | 300 |
| `universe_min_holders` | 1000 |
| `no_vistas_slots` | 288 |
| `recargo_no_vistas` | 0.30 |
| `sana_fraccion_entrada` | 0.5 |
| `sana_liquidez_minima_usd` | 50000 |
| `sana_impacto_venta_max` | 0.15 |
| `bootstrap_remuestreos` | 10000 |
| `percentil_bajo` | 1.25 |
| `percentil_alto` | 98.75 |
| `mde_factor` | 3.1 |
| `mde_limite` | 0.03 |
| `etiqueta_sombra` | shadow-v2 |
| `etiqueta_bootstrap` | bootstrap-v2 |
| `etiqueta_nula` | random_eligible-v2 |
| `rug_tasa_decide` | 0.02 |
| `cobertura_diaria_minima` | 0.90 |
| `min_entradas` | 500 |
| `min_tokens` | 30 |
| `max_cuota_token` | 0.10 |
| `desvio_exclusion_max` | 0.10 |
| `censura_horas` | 48 |
| `bloqueo_horas` | 24 |
| `min_semanas` | 8 |
| `min_dias_con_entradas` | 40 |
| `max_semanas` | 26 |
| `nivel_t_una_cola` | 0.0125 |
| `coste_multiplicador_decide` | 1.5 |
| `no_vistas_max_fraccion` | 0.05 |
| `equilibrio_rug_fragil` | 0.05 |
