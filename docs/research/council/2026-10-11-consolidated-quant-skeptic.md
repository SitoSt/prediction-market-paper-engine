# Escéptico cuantitativo, 2.ª ronda: monedas medianas/grandes (11-oct-2026)

Solo lectura. Marcas: [V] leído en fuente (aquí, de resultados de búsqueda y de los ficheros del repo, no de los PDF completos), [S] suposición o cálculo propio.

## 0. Lo primero, sin adornos
**Cambiar de monedas no da ventaja por sí solo.** Quitamos el rug de recién nacidas (un riesgo real) pero entramos en un terreno con más participantes, bots de arbitraje y MEV, y donde el coste por operación sigue siendo del orden de 1-3 % ida y vuelta. Mi prior: **negativa**. Lo normal es que toda estrategia simple de entrada dé ≈ −coste, igual que el backtest del 10-oct (ruptura −2,39 %, caída −1,90 %, azar −2,55 %). Una conclusión "no hay ventaja / seguir sin dinero real" es lo más probable y es un resultado legítimo.

## 1. Estrategias candidatas y qué razón hay para cada una
Evidencia pública (poca y de mercado centralizado, no de DEX de Solana):
- [V] Revisión de momentum cripto (AUT, "Time Series and Cross Sectional Momentum in the Cryptocurrency Market", https://acfr.aut.ac.nz/__data/assets/pdf_file/0009/918729/Time_Series_and_Cross_Sectional_Momentum_in_the_Cryptocurrency_Market_with_IA.pdf): momentum de serie temporal fuerte, cross-seccional débil; con costes y liquidaciones, muchas carteras con retornos "significativos" dejan beneficios no significativos.
- [V] "Up or down? Short-term reversal, momentum, and liquidity effects in cryptocurrency markets" (https://earsiv.medeniyet.edu.tr/items/23a96c9f-3952-4bdf-aec5-abafb3aaab70): reversión semanal en monedas pequeñas e ilíquidas; momentum semanal en grandes y líquidas. Reversión a 4-6 semanas.
- [V] Otro estudio (resumen HSE, https://www.hse.ru/en/news/research/559533243.html): máximo momentum con ventanas de ~2 semanas; rebalancear semanalmente cuesta mucho, mejor horizontes largos.
- [V] Costes: Bitquery sobre slippage en pump.fun (https://bitquery.io/blog/analyzing-slippage-pumpfun-trading-dynamics) y arXiv 2502.10512 (manipulación en tokens nuevos de DEX, sándwich más rentable en pools de baja liquidez, https://arxiv.org/html/2502.10512v2). Es evidencia de tokens nuevos; de medianas en Solana **no he encontrado** estudio sólido.
- Todo lo anterior son carteras diarias/semanales en CEX. [S] Nada demuestra que valga para entradas de horas con coste de DEX. Los efectos citados son además bruto de comisión y de universo con sesgo de supervivencia (listados actuales).

Candidatas, con razón de ser:
1. **`random_eligible` (nula)**: obligatoria. Mismo universo, misma regla de elegibilidad, mismas salidas. Sin ella nada se interpreta.
2. **`no_trade`**: control de contabilidad (cero por definición).
3. **Momentum/ruptura de varias horas (p. ej. cierre sobre máximo de 24 h) con horizonte 1-3 días**: la única con apoyo teórico débil (momentum en líquidas). Horizonte largo para que el coste (2,5 %) pese menos sobre el movimiento esperado. Razón de ser: baja-media.
4. **Reversión tras caída fuerte (−10 % en 1 h) con horizonte de horas**: apoyo solo en monedas ilíquidas, justo donde el coste es peor y el riesgo de "cuchillo que cae" mayor. Razón de ser: baja.
5. **Sin razón de ser (no probar)**: `new_pool_momentum` y `RulesProvider` tal como están (diseñados para pools nuevos; en consolidados dan la puntuación base a casi todo, así que ≈ nula). Cualquier cosa con señal de "trader/cartera famosa" queda fuera hasta que el usuario lo pida.
Máximo 3 estrategias activas (ruptura, caída, nula) + `no_trade`; cada una añadida sube el riesgo de falso positivo (ver §3).

## 2. Efecto mínimo detectable [S, cálculo propio]
Del backtest del 10-oct: IC95 de la diferencia ±1,2 pp con n≈441 vs 575, lo que implica desviación típica por operación ≈ 8-9 %. Con ese σ:
- 500 entradas por brazo, observaciones independientes: error típico de la diferencia ≈ 8,5·√(2/500) ≈ 0,54 pp; efecto mínimo detectable (80 % de potencia, 5 % bilateral) ≈ **1,5 pp por operación**.
- Pero no son independientes (mismo día, mismo régimen, solapes). Con efecto de diseño 2-4: **≈ 2-3 pp** por operación.
- Y con coste ≈ 2,5 pp, para que la estrategia sea **rentable neta** (no solo mejor que la nula) hace falta una ventaja bruta ≥ 2,5 pp **más** el margen de detección. Un efecto de 2-3 pp por operación de horas es mucho en un mercado líquido [S]. Conclusión: con 4 semanas y 500 entradas, el resultado más probable aunque haya un efecto pequeño real es "no concluyente".
- Si el horizonte pasa a días, caen las entradas por semana y sube el σ: más lento aún. Calcular el MDE de verdad con la varianza de la nula de los datos nuevos, antes de evaluar, y publicarlo.

## 3. Propuesta de PREREGISTRO NUEVO (`memecoin-go-no-go.md` no se toca)
Fichero nuevo, p. ej. `docs/research/consolidated-go-no-go.md`, commit propio **antes** del primer dato del corte.

**Unidad estadística.** Retorno neto por entrada = (valor de salida − valor de entrada − comisiones y slippage) / valor de entrada, en SOL. Una entrada por (token, ventana de bloqueo): tras salir, el token queda bloqueado N horas (fijar, p. ej. = horizonte). Nunca PnL en dinero.

**Universo.** Regla aplicada en cada instante y registrada: edad ≥ 14 días, liquidez ≥ X, volumen 24 h ≥ Y, base no stable/SOL/wrapped. Guardar **todos** los pools que cumplen la regla en cada barrido (también los que luego mueren) para tener la lista completa de elegibles; nunca recalcular el universo con datos futuros. Pools que desaparecen o pierden >80 % de liquidez cuentan en la muestra.

**Nula.** `random_eligible`: se elige al azar entre los elegibles **en el mismo instante** de cada señal (emparejado por tiempo), con las mismas salidas, tamaño, bloqueo y costes. Semilla fijada. Idealmente varias nulas por señal (p. ej. 20 sorteos) para estabilizar la nula; el contraste es la media de la diferencia emparejada.

**Plan de operación.** Un solo plan fijado a priori, común (stop, objetivo, horizonte máximo), sin barridos. Valores concretos los fija el usuario/consejo antes del corte; yo advierto: el stop corto en monedas volátiles genera muchas salidas por ruido y el coste lo come.

**Contraste.** Bootstrap por bloques temporales (día) sobre la diferencia emparejada estrategia−nula; 10.000 remuestreos, semilla fija, IC95; programarlo y probarlo antes del corte (hoy no existe en `src/`, según el escéptico anterior). Reportar nº de bloques efectivos.

**Umbrales de descarte (cualquiera basta, "no-go")** [S, a ajustar por el usuario antes de fijar]:
- IC95 de la diferencia incluye 0 o es negativo.
- Media neta por entrada ≤ 0 con coste base **o** con el coste ×1,5 (el coste de 2,5 % es suposición, no verificado en fuente primaria).
- Quitando el mejor 5 % de entradas la media neta deja de ser positiva; o un solo token/día aporta >25 % del PnL positivo.
- Signo distinto en cada mitad temporal.
- Con rug/pérdida de liquidez asumida en 0,02 y 0,05 (en consolidados mucho menos que 0,10/0,30), el resultado no se mantiene.
Un "go" solo significa "merece más investigación", como en el documento original.

**Muestra mínima.** ≥ 500 entradas por estrategia **y** ≥ 4 semanas **y** ≥ 25 días con entradas **y** ≥ 30 tokens distintos con ninguno por encima del 10 % de las entradas. Si no se alcanzan, el veredicto es "insuficiente" sin interpretar. Publicar el MDE calculado con la varianza de la nula del propio corte. Periodo de evaluación fijado y disjunto del de calibración (los datos del backtest del 10-oct son solo humo).

**Sesgos a evitar (y cómo se miden):**
- Supervivencia: regla de universo aplicada en cada momento; lista de elegibles guardada; incluir los que mueren. El backtest del 10-oct usaba el volumen de hoy: eso lo invalida como evidencia.
- Solapamiento: una entrada por token y ventana de bloqueo; bootstrap por días; exposición máxima por ventana común a todas.
- Selección/muestreo: la tasa de elegibles no muestreados (429/topes) debe ser <5 % y publicada; las pérdidas de muestreo no son aleatorias (más en liquidez baja).
- Ejecución: entrada al siguiente precio observable tras la señal (latencia fijada), stop evaluado con el mismo muestreo para todas, hueco de salida reportado; fills de stop optimistas ante gaps.
- Comparaciones múltiples: declarar el número de estrategias y variantes (≤3 + nula); cada variante nueva obliga a corte nuevo.
- Costes: reportar ticket real con 0,2 SOL (~22 USD): coste ida y vuelta, según la tabla del spike, 2,2-2,4 % a 10-20k USD de liquidez y 3,6-5 % con 2.500-5.000 USD; un universo con liquidez ≥ 200 k reduce el impacto pero el suelo de comisiones (≈1-2 %) y la comisión de red pesan igual. Verificar comisiones reales en fuente primaria antes del corte [S].
- SOL vs USD: fijar de antemano en qué unidad se mide (retorno en SOL propuesto) y reportar ambas.

## 4. Cuántas entradas son realistas [S]
Con universo estricto (≥200 k de liquidez, ~15-20 tokens) y bloqueo de varias horas, una señal de ruptura de 24 h da quizá unas decenas de entradas por semana, no cientos. **500 entradas en 4 semanas probablemente no se alcancen** con una sola estrategia; podrían tardar 3-6 meses o requerir un universo más amplio (liquidez ≥50-100 k, 60-100 tokens), con más ruido y coste. No lo sé hasta contar elegibles; hacerlo sin mirar PnL, y fijar el universo definitivo tras contarlo y antes de evaluar. No bajar el 500 por comodidad: si no se llega, "insuficiente".

## Recomendación
1. Asumir prior negativa y decirlo: el objetivo es medir, no encontrar una estrategia.
2. Probar solo: nula `random_eligible` emparejada, `no_trade`, ruptura de 24 h y caída/reversión. No usar `new_pool_momentum` ni `RulesProvider` aquí.
3. Escribir el preregistro nuevo con lo de §3, con la unidad en retorno por entrada en SOL, bootstrap por bloques programado y probado antes, y el MDE publicado.
4. Contar elegibles (sin PnL) antes de fijar universo y plan; aceptar que puede tardar meses.
5. Aplicar los mismos plan, tamaño, cierre y muestreo a todas; fechar cualquier cambio antes del corte.

## Lo que no sé
- Estudios revisados por pares sobre momentum/reversión en tokens medianos de DEX en Solana a horizontes de horas: no encontré ninguno [S: pueden existir].
- El coste real de un swap pequeño en las pools concretas (comisión del DEX, prioridad, tip): sin fuente primaria.
- La σ real de la nula con este universo y plan, por tanto el MDE exacto.
- Cuántos pools cumplen la regla de universo en cada momento y cuántas señales saldrán por semana.
- Los valores de comisión, rug y bloqueo que el usuario aceptará fijar.
