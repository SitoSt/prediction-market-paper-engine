# Plan de cada operación (Gestor de operaciones, 11-oct-2026)

Solo paper. Marcas: [V] leído en fuente, [S] suposición o de memoria.

## 0. Qué hace hoy el motor (leído en el código) [V]
- La decisión (compra o venta) se toma al ver un snapshot y se **ejecuta en el siguiente snapshot del mismo pool** tras 5 s, al precio de ESE snapshot (`engine.py`, `_execute_due`). Es decir, ya hay un hueco: con muestreo de 60-300 s, un stop se decide en la observación N y se llena en la N+1. Es conservador en tiempo, pero **no modela el camino entre observaciones** (un pico +80 % y vuelta a +10 % entre dos muestras no se ve).
- `exit_reason` (`strategy.py`) compara el spot con entrada +50 % / −20 % / 1 800 s. Los umbrales se aplican al precio spot, la venta se cotiza con la curva constante-producto (impacto + comisión 0,5 %).
- Un pool que deja de verse bloquea la posición para siempre (diagnóstico del brief).
- Rug: `is_unsellable` es un sorteo por pool con tasa 0,10 (suposición); no depende de la caída de precio ni de la liquidez.

## 1. Plan de operación propuesto (una "ficha" fijada ANTES de comprar)
Campos, todos calculados al decidir y guardados con la orden (inmutables):

| Campo | Regla por defecto | Nota |
|---|---|---|
| Entrada | precio de referencia = spot del snapshot de decisión; compra real en el siguiente snapshot, rechazada si el precio real se desvía más de +X % (sugerido 10 %, [S]) del de referencia | hoy no hay tope de desvío; ver §2 |
| Tamaño | importe en USD fijado por el plan de dinero (otro miembro del consejo) | fuera de mi alcance |
| Stop inicial | −20 % sobre el precio de compra real | mantener (§4) |
| Objetivo parcial | vender 50 % al +50 % (recupera el coste con margen) | "salida escalonada" |
| Dejar correr | el 50 % restante con trailing stop del 25 % bajo el máximo visto en snapshots; el stop pasa a break-even tras el parcial | trailing medido solo sobre precios observados |
| Techo | trailing sin objetivo fijo, pero cerrar todo al +300 % (valor [S], solo evita que una posición quede "para siempre") | |
| Tiempo máximo | 30 min si nunca fue rentable; 2 h si el parcial ya se cumplió | |
| Pool desaparecido | si pasan 3 intervalos de muestreo (p. ej. 15 min en cadencia lenta) sin snapshot: cerrar a **cero** (pérdida total) en el snapshot sintético "pool_lost" | conservador; evita ocupar caja eternamente |

Justificación:
- Un stop es un disparador que se convierte en orden de mercado; el precio de ejecución puede diferir mucho del precio stop en mercados rápidos [V: SEC/investor.gov vía búsqueda, https://www.sec.gov/fast-answers/answersstoplim ; no pude abrir la página completa, solo el resumen del buscador].
- Un trailing stop sigue al máximo con una distancia fija [S, definición estándar; Investopedia e investor.gov dieron 403/bloqueo al intentar leerlas]. No tengo fuente que dé el 25 % como valor óptimo: es un valor de partida, no calibrado.
- Perfil de memecoins nuevas: la gran mayoría muere o hace rug rápido (Solidus Labs: 98,7 % de tokens de Pump.fun con pump-and-dump o rug; 93 % de pools de Raydium con rasgos de rug suave) [V solo en el resumen de búsqueda: https://thedefiant.io/news/defi/alarming-99-of-memecoin-launches-on-pumpfun-are-pump-and-dumps-or-rug-pulls-report]. Implica: asimetría de cola (pocos ganadores grandes, muchos ceros). Vender parte pronto reduce el riesgo de devolverlo todo; dejar correr el resto es lo único que captura la cola. Es razonamiento, no prueba de rentabilidad.
- Ningún valor de arriba está probado como rentable con estos datos. Los valores son parámetros fijados de antemano, no optimizados.

## 2. Realismo con observaciones cada 60-300 s
Principios conservadores (aplicar igual a todas las estrategias):
1. **Fill siempre en la observación posterior, nunca al precio objetivo.** Ya es así. Mantenerlo. No simular "limit order llena a +50 %": sería optimista.
2. **Asimetría de huecos:** si el snapshot de decisión ya está más allá del objetivo, la venta usa el precio del snapshot siguiente (puede ser mejor o peor; no recortarlo al objetivo ni subirlo). Para el stop, nunca llenar mejor que el stop: llenar a `min(precio del siguiente snapshot, precio del stop)`. Para el objetivo, llenar a `precio del siguiente snapshot` (sin tope superior pero sin suelo en el objetivo). Así los errores del hueco no favorecen al simulador. [S: elección de diseño]
3. **Trailing solo con máximos observados.** Se subestima el máximo real, por tanto el trailing se activa tarde y sale con retraso: sesgo conservador en ganancias, pero NO en pérdidas rápidas. Aceptado y documentado.
4. **Rug / no vendible:** hoy es sorteo independiente. Mejora conservadora: además, si el snapshot muestra liquidez < X % de la de entrada (p. ej. −70 %), la venta se cotiza con ese snapshot (ya lo hace la curva) y se marca como riesgo. Esto cambia el modelo de rug, así que debe tratarse como cambio dateado.
5. **Pool perdido:** cierre a cero tras N intervalos (ver tabla). Es el peor caso defendible.
6. **Liquidez baja:** `quote_sell` ya aplica impacto; para venta parcial cotizar solo la cantidad vendida y mantener el resto con su propio valor marcado.

Cambios de diseño (sin código):
- `strategy.py`: sustituir `exit_reason` por una función sobre un **plan** inmutable (stop, objetivo parcial, trailing %, techo, tiempo máx.) y estado por posición (máximo observado, parcial hecho). `OpenPosition` necesita esos campos.
- `engine.py`: guardar el plan en `_Position`; permitir **venta parcial** (hoy la venta cierra toda la posición y borra `_positions`); vigilar todas las posiciones en cada snapshot del reloj global (no solo del mismo pool) para detectar "pool perdido"; regla de llenado del stop con `min(...)`.
- Registrar en cada trade el plan y el motivo exacto, para auditar.

Preregistro/go-no-go: esto cambia el modelo de salida, no la regla de entrada. Debe fecharse antes de evaluar, aplicarse igual a `random_eligible`, y los resultados anteriores (plan antiguo) no se mezclan con los nuevos. Los criterios go/no-go (500+ entradas, 4+ semanas, rug 0,10/0,30) no cambian, pero el contador de 4 semanas debería reiniciarse para la versión nueva del plan [S: lo decide el humano].

## 3. ¿Quién decide qué?
**Recomendación: plan común.** La estrategia decide solo **cuándo y en qué pool entrar** (y, si acaso, la prioridad); el plan (stop, parcial, trailing, tiempo) es idéntico para momentum, gated y aleatoria. Razón: el repo ya declara que las salidas compartidas "aíslan la regla de entrada" (`strategy.py`, docstring de `exit_reason`) y la línea nula solo sirve si el plan es el mismo. Si cada estrategia trajera su plan, no sabríamos si gana por la entrada o por la salida. Variantes de plan (p. ej. solo stop/objetivo vs. escalonado) se prueban como **conjunto separado** aplicado a todas, nunca mezcladas con el cambio de estrategia.

## 4. Qué del diseño actual es defendible
- **Stop −20 %**: defendible como pérdida acotada por posición, pero con datos cada 60-300 s y caídas bruscas el fill real será bastante peor (puede ser −50 % o cero). Mantener el número, modelar el fill pesimista. [S]
- **Objetivo +50 % que cierra todo**: no defendible como única regla: corta la cola de ganadores, que es donde está el valor si lo hay, y no refleja lo que pidió el usuario (dejar correr). Sustituir por parcial + trailing.
- **Max hold 30 min**: defendible como límite de capital inmovilizado, pero arbitrario y corto para "dejar correr"; solo ligarlo a posición no rentable. No está calibrado [S].
- **Spot sin camino intermedio ni tope de desvío de entrada**: no defendible; añadir tope de desvío en la compra.
- **Sorteo de rug independiente del precio**: aceptable como suposición declarada, pero conviene reportar siempre 0,10 y 0,30.

## Recomendación
Plan común y fijado antes de comprar: stop −20 % sobre el fill real, venta del 50 % al +50 %, trailing 25 % sobre el máximo observado para el resto (con stop a break-even), techo +300 %, 30 min / 2 h de máximo, y cierre a cero si el pool no se ve en 3 intervalos. Fills siempre en la observación siguiente, el stop nunca mejor que su nivel, el objetivo sin suelo. Aplicar a todas las estrategias, fechar antes de evaluar y no mezclar datos con el plan antiguo.

## Lo que no sé
- Si 25 % de trailing, +50 % parcial o +300 % de techo son buenos valores: no tengo datos propios ni fuente que los valide; son puntos de partida a mantener fijos (no ajustar mirando resultados).
- Distribución real de pumps de pools nuevos en GeckoTerminal, y cuánto se pierde entre observaciones: se puede medir con el OHLCV ya spikeado, no lo he hecho.
- No pude abrir Investopedia ni investor.gov (bloqueos 403); las citas vienen de resúmenes de búsqueda.
- Cómo interpretar con exactitud "sin perder ese SOL": no es mi tema; un stop por posición no garantiza no perder el capital total.
