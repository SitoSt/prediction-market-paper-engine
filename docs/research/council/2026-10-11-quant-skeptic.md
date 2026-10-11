# Escéptico cuantitativo (consejo 11-oct-2026)

Solo lectura. Datos: copia de `data/memecoin.db` solo para contar pools/entradas posibles, sin PnL. Sin fuentes externas nuevas: lo que sigue es lógica estadística estándar [S] y lectura del código/documentos del repo [V].

## Hallazgo previo importante
- [V] `go-no-go.md` exige intervalo bootstrap de la diferencia contra `random_eligible`, pero `grep bootstrap|resample` en `src/` no encuentra nada. `reports.py` solo da media/mediana/p10 de PnL en USD. El contraste del criterio 2 **no existe aún**: hay que escribirlo y fijarlo (método, semilla, nº de remuestreos) antes de evaluar.
- [V] `summarize_trades` mide PnL en dinero por posición; con tamaño variable eso deja de ser comparable.

## 1. Qué invalida el preregistro y qué no
Regla: invalida todo cambio que modifique **qué entradas se abren o cómo se miden sus resultados**. No invalida lo que solo corrige contabilidad sin cambiar decisiones.

- NO invalida (si se hace sin cambiar resultados de posiciones normales): logs/diagnóstico, más métricas, vigilancia que solo registra.
- SÍ invalida: plan por operación (objetivo/trailing/salida distintos), reparto por presupuesto de riesgo (cambia qué entradas pasan y su tamaño), cierre conservador de pools sin muestreo, cualquier cambio de muestreo del recolector (cambia qué pools existen en la muestra y cuándo se observa el stop). Cambia el criterio 3 (cola de pérdidas: "pérdida máx. ≤100 % de la orden") solo en la forma, no en el fondo; conviene redefinirlo por entrada normalizada.
- Procedimiento:
  1. Congelar la versión actual como `simulador v1` (etiqueta git + columna/versión en `runs`). Sus datos (incluidas las 8 entradas y 2,5 días) son solo diagnóstico/humo; ya lo dice el preregistro del agente para datos previos al corte.
  2. Escribir un preregistro `v2` en un commit aparte, anterior a toda evaluación: reglas de plan, presupuesto, cierre de pools, muestreo, unidad estadística, bootstrap, parámetros congelados, fecha de corte nueva.
  3. Corte nuevo: solo cuentan snapshots recibidos después del commit v2. Las 4 semanas y 500 entradas se reinician. Lo viejo no se mezcla.
  4. Aplicación idéntica: `strategy` solo propone entrada; plan, tamaño, cierre y muestreo son del **motor** y comunes a `new_pool_momentum`, `agent_gated_rules` y `random_eligible`. `no_trade` como control de contabilidad.
  5. Si luego hay que cambiar algo: `v3`, corte nuevo (misma regla que el preregistro de agentes).
- Cuidado: [V] el preregistro del agente fija "pesos del código en el commit"; si el motor cambia, esa versión de `rules` debe volver a pasar por el procedimiento (nueva etiqueta, mismos pesos).

## 2. Muestra y unidad estadística
- "500 entradas" con tamaños distintos y solapes ya no es 500 observaciones independientes. Unidad: **retorno neto por entrada** = PnL neto / capital efectivamente asignado (o, mejor, R múltiplos: PnL / pérdida máxima planificada), incluyendo rug y atascadas como -100 %. Nunca PnL en dinero.
- Dependencia [S]: las entradas del mismo pump/hora/día comparten régimen; las de un mismo pool no se repiten (una entrada por pool). El número real de observaciones independientes es menor que 500.
- Contraste: bootstrap **por bloques de tiempo (día, o ventanas de 6-12 h)** sobre la diferencia estrategia-nula, emparejando por pool (la línea nula elige entre los mismos pools elegibles). Con ~28 días, ~28 bloques: intervalos anchos y honestos. Remuestrear por pool sin bloques sería demasiado optimista. Reportar también por red (solana/base) sin ajustar después.
- Cuántos hacen falta: la rejilla de datos disponible (pools primeros vistos: 1 554 el 9-oct parcial, 11 428 el 10-oct, 2 936 el 11-oct parcial; elegibles ~1 473 y con señal de momentum 415, 306 tras riesgo en 1,7 días [V diagnóstico]) permite en teoría cientos de entradas por semana **sin** restricción de capital. Con presupuesto de riesgo, el ritmo real lo marca el capital: si cada entrada arriesga p. ej. 5 % del saldo y no puede haber más del 100 % en riesgo, caben pocas simultáneas; con posiciones de media hora rotan rápido, así que puede alcanzar cientos/semana. No sé la cifra real hasta simular.
- Suficiente: ≥150-200 entradas/semana y ≥25 días con entradas. Poco informativo: <50/semana (500 tardaría >2 meses), o entradas concentradas en pocos días (el criterio "quitar el mejor 5 %" y la estabilidad por mitades fallarían por construcción), o ≥30 % de las entradas aglomeradas en 2-3 pumps.
- Potencia [S]: con rug 10-30 % y retornos de cola gruesa, detectar una diferencia pequeña frente a la nula con 500 entradas es poco probable; lo esperable es "no concluyente". Hay que decir antes qué efecto mínimo se considera detectable (calcularlo con la varianza de la nula en datos v2, no de la estrategia).

## 3. Sesgos por propuesta (y cómo medirlos)
- **Cierre conservador sin muestreo**: bajo (a -100 % o a último precio) es sesgo de supervivencia/pesimismo; si se cierra al último precio, es optimista y sesga a favor de pools que "dejan de verse" justo tras subir. Medir: fracción de posiciones cerradas por este motivo y su retorno; reportar resultados con cierre a -100 %, a último precio y a -50 %. Mejor causa raíz: arreglar el muestreo (ver abajo). Si el cierre depende de la estrategia (p. ej. momentum entra en pools más rápidos y volátiles) no es neutral aunque la regla sea común.
- **Muestreo**: los pools perdidos por 429/tope 300 no son aleatorios (liquidez, edad). Medir tasa de pools vistos-pero-no-seguidos antes/después y por liquidez. Cambiar el muestreo cambia la población: es parte de v2.
- **Restricción de capital como selección**: con presupuesto escaso, las primeras señales del día ocupan el capital y las siguientes se pierden; estrategia y nula pueden ocupar capital distinto (duración de posición) y compararse con muestras diferentes. Medir: entradas rechazadas por presupuesto por estrategia; evaluar además **sin restricción de capital** (cada entrada con tamaño unitario, retorno normalizado) como análisis principal de ventaja, y con capital como análisis de cartera. Así no se mezclan.
- **Stops con huecos**: el motor mira snapshots cada 60-300 s; un stop -20 % se ejecuta al precio del siguiente snapshot, con huecos que pueden ser -60 %. Con plan por operación (trailing) peor: la vigilancia debe usar el mismo precio y tiempo para todos. Medir: distribución de `precio_de_salida/precio_del_stop`; reportar el máximo hueco; el criterio "pérdida ≤100 % del tamaño" se cumple por construcción sin apalancamiento y no dice nada.
- **Entradas correlacionadas en un pump**: bootstrap por bloques, límite de exposición por ventana (común a todas), reportar nº efectivo de bloques.
- **Optimismo del trailing/objetivo**: objetivos y trailings optimizados sobre los mismos datos sobreajustan. Fijarlos a priori (un valor, sin barrer) o barrer en datos de calibración disjuntos.

## 4. "No perder el SOL" frente al test de ventaja
No se contradicen si son dos preguntas con dos informes:
- A) **Supervivencia del capital** (objetivo del usuario): en paper, ¿el saldo de 1 SOL terminó sobre o bajo 1 SOL, drawdown máximo, peor día, nº de ruinas en simulaciones por bloques? Un freno de seguridad (parar al perder X %) es una regla de **riesgo**, no prueba de ventaja. "No perder" es una restricción, no una garantía: con colas de rug es [S] imposible garantizarlo; lo máximo es limitar la pérdida esperada y su probabilidad.
- B) **Ventaja** (go/no-go): retorno normalizado por entrada vs nula, bootstrap por bloques, rug 0,10/0,30.
- Un resultado A bueno (no perdió) con B nulo = no hay ventaja, solo poca exposición (`no_trade` también "no pierde"). Reportar siempre ambos lado a lado, junto a `no_trade` y la nula. Si la regla de parada se activa, el periodo posterior queda sin operar: fijar de antemano si se reinicia y cómo se cuenta.
- La conversión USD→SOL: [V] el simulador trabaja en USD. Para "1 SOL" hay que fijar de antemano cómo se valora (SOL/USD de qué fuente y cuándo); si no, el saldo cambia solo con el precio del SOL. Reportar en USD constante y en SOL por separado.

## 5. Reglas de higiene
1. Un `v2` fechado por commit antes de cualquier evaluación; nada de v2 se toca tras ver sus datos (si hay que tocar: v3, corte nuevo).
2. Parámetros del plan (objetivo, stop, trailing, riesgo por operación, tope total) con un solo valor fijado a priori; sin barridos sobre el periodo de evaluación.
3. Mismo motor, mismo plan, mismo muestreo para todas las estrategias y la nula; la estrategia solo decide si entrar.
4. Unidad: retorno normalizado por entrada, atascadas a -100 %; bootstrap por bloques escrito y con semilla antes del corte.
5. Datos previos al corte: solo humo. Copia `.backup` antes de evaluar; una sola evaluación por versión.
6. Informar todo el abanico de sensibilidad (cierre conservador, rug 0,10/0,30, latencia x2, sin/con capital) aunque guste o no; sin "mejor escenario".
7. Publicar cuántas versiones/variantes se probaron (control de comparaciones múltiples).
8. Resultado válido: "no concluyente / seguir recogiendo datos".

## Recomendación
Tratar el rediseño como `simulador v2` con preregistro, corte y reinicio de las 4 semanas/500 entradas; arreglar primero el muestreo (causa raíz) y el cierre de pools no muestreados con la regla más pesimista como principal y las demás como sensibilidad; implementar el bootstrap por bloques antes de evaluar; reportar por separado ventaja (retorno por entrada, sin restricción de capital) y cartera/supervivencia (1 SOL, drawdown, vs `no_trade`).

## Lo que no sé
- Cuántas entradas/semana saldrán de verdad con presupuesto de riesgo; hay que simular con datos v2, mirando solo conteos.
- La varianza de la línea nula y por tanto el efecto mínimo detectable con 500 entradas.
- Por qué el recolector dejó de muestrear esos pools (hipótesis 429/tope 300, sin verificar [V diagnóstico]).
- Si los nuevos tamaños y el 1 SOL se miden en USD o SOL: decisión del usuario.
