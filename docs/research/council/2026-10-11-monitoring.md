# Vigilancia del recolector (ingeniero de vigilancia, 11-oct-2026)

Solo lectura sobre una copia de `data/memecoin.db` (9-oct 18:20 a 11-oct 11:44 UTC, 41 h) y `logs/memecoin-collect.log`. Marcas: [V] medido o leído en la fuente, [S] suposición. No se miró ningún PnL.

## 1. Diagnóstico: por qué p59/p60/p62 dejaron de verse

**Causa principal [V]: el tope `max_tracked_pools = 300` se llena y no se libera hasta 24 h después.**
- Pools con muestras más de 65 min tras su creación (es decir, realmente vigilados): 300 nacidos en la hora 9-oct 18h, solo 3 entre medias, y 297 nacidos en la hora 10-oct 18h. En `collector.py` un pool solo entra en `_tracked` si hay hueco, y solo sale por `track_max_age_seconds` (24 h). El primer lote ocupó los 300 huecos al arrancar y no se abrieron hasta 24 h después; el segundo lote los volvió a llenar (siguen llenos hasta ~11-oct 18-19 UTC).
- Prueba cruzada: pools elegibles de Solana nacidos 9-oct 18h tienen mediana 93 muestras; los de 10-oct 18h, 80; los de todas las demás horas, 1.
- p59/p60/p62 (pools de Base) no estaban vigilados: tenían 10-11 muestras cada ~1-3 min porque aparecían una y otra vez en la página 1 de `new_pools` (`_store` guarda una muestra cada vez que lo ve). Cuando salieron de esa página (edad 11-35 min) no volvió a haber muestras. Eso explica los "cortes" a las 21:14 y 21:39: son cohortes que caen de `new_pools` a la vez.

**Causa agravante [V]: el recolector está casi dormido buena parte del día.** Peticiones con datos por hora: 160-280 en horas buenas, 3-25 en ~19 de las 41 h (9-oct 22h a 10-oct 07h; 10-oct 23h a 11-oct 07h). `pmset` muestra "Maintenance Sleep ... Using Batt": el Mac duerme con batería. `caffeinate -s -i -w 67171` solo impide dormir con corriente (la opción -s); la causa del sueño nocturno es [S] muy probable, no probada.

**Causa agravante [V]: el presupuesto real es corto.** En las horas buenas hay ~280 peticiones válidas/h (≈4,7/min) y 150-160 respuestas 429/h; 813 líneas 429 en total. Con 300 pools a 60 s hacen falta 10 llamadas/min solo para muestrear.

**Cifras [V]:** pools elegibles (liquidez ≥5 000 $ y edad 5-60 min en algún snapshot) con ventana completa de 30 min tras ser elegibles: 1 479. De ellos 1 356 no estaban vigilados; 1 261 (85 %) tuvieron un hueco >10 min dentro de esos 30 min; 524 no tuvieron ninguna muestra después. Hueco máximo mediano en 30 min: 1 647 s (no vigilados) frente a 283 s (vigilados). Solana peor que Base (66 % vs 24 % sin ninguna muestra posterior). Hueco típico entre muestras (pools con ≥3): Solana 302 s mediana, p90 1 592 s; Base 63 s, p90 328 s.

**Respuesta:** el tope de 300 y la prioridad (cualquier pool nuevo con liquidez ≥2 000 $ ocupa hueco; en Solana 9 868 de 13 991 pools pasan ese corte porque la liquidez inicial suele ser un valor teórico ~2 400 $) explican casi todo. Los 429 y el sueño del Mac empeoran la densidad pero no explican por sí solos que los pools no se vigilen.

## 2. Límites de las APIs y presupuesto

- GeckoTerminal sin clave: 30 llamadas/min [S, de nuestra investigación previa `memecoin-viability-2026-10-09.md`; no pude confirmarlo en la documentación oficial, la página FAQ redirige a docs.coingecko.com, que solo dice "Keyless: límite por IP compartido"]. Medido: la 4.ª petición rápida da 429 y salen ~4,7 válidas/min sostenidas; el límite efectivo es menor que el nominal [V]. Hasta 30 pools por llamada en `pools/multi` [V, medido el 9-oct].
- DexScreener: 60 req/min en endpoints de perfiles/boosts [V, https://docs.dexscreener.com/api/reference]; no pude verificar el límite ni el máximo de direcciones de `pairs`/`tokens` (se dice 300/min en terceros [S]). Sin garantía de cobertura de Solana por pool nuevo.
- Jupiter sin clave: 0,5 req/s = 30/min [V, https://developers.jup.ag/docs/api-setup]; no se confirmó máximo de ids en Price API. Solo da precio, sin liquidez ni transacciones.
- Birdeye: no pude leer límites (404/403) [no verificado]. Solana RPC pública: 100 peticiones/10 s por IP, 40 por método, "no pensada para producción" [V, https://solana.com/docs/core/clusters]; da estado on-chain, no precio de pool sin decodificar.
- Cálculo con el límite medido (4,7 llamadas/min × 30 pools = ~140 muestras de pool/min; con el nominal 30/min serían ~900). Pools elegibles nuevos: ~36/h (1 479 en 41 h); cada uno es comprable hasta 60 min de edad y se mantiene hasta 30 min más, así que ~55-60 pools "calientes" a la vez. A 60 s: 60 muestras/min = 2 llamadas/min. Candidatos que aún no llegan a 5 000 $ (Solana ~240/h ≈ 240 vigilables a la vez): a 180 s son 80 muestras/min = ~3 llamadas/min. Descubrimiento: 1-2 llamadas/min. Total ~7 llamadas/min: cabe con el límite nominal, **no** con el medido de 4,7. Hay que medir el límite real antes de fijar los intervalos [S].

## 3. Diseño de vigilancia (sin código)

1. **Nivel A (caliente):** pool que alguna vez cumplió los umbrales del simulador (liquidez, edad) desde que aparece hasta `max_age + max_hold + margen` (≈ 95 min), o con posición simulada abierta: 30-60 s. Nunca se expulsa por el tope.
2. **Nivel B (candidato):** edad <60 min y liquidez entre 2 000 y 5 000 $, o con señal de volumen creciente: 120-180 s; asciende a A al cruzar los umbrales.
3. **Nivel C (resto):** solo lo que vea el descubrimiento; sin hueco reservado.
4. Los topes se aplican por nivel (A sin tope práctico; B limitado), y se expulsa por antigüedad del nivel, no por "primero en llegar". Reserva fija (~30 % de llamadas) para A. El orden dentro de cada nivel: el más atrasado respecto a su intervalo.
5. Tras un 429: enfriamiento exponencial con tope, sin saltarse A; los B/C se posponen. Registrar cada 429 y cada hueco.
6. Persistir en la base de datos el estado de vigilancia (pool, nivel, último muestreo) para que un reinicio lo recupere en lugar de perderlo.
7. **Dormir:** correr con corriente y `caffeinate -dimsu`, o en una máquina siempre encendida; un hueco de horas invalida todo lo demás.

**Métrica de cobertura (calculable offline, sin PnL):** para cada pool elegible, cobertura = fracción de los 30 min posteriores a su primer snapshot elegible con hueco máximo ≤ 180 s. Umbral propuesto [S]: ≥90 % de pools elegibles con hueco máximo ≤ 180 s y 0 con ninguna muestra posterior; y al menos 40 peticiones válidas en ≥95 % de las horas. Hoy: 15 % de pools con hueco ≤10 min. Publicar el número cada día; si no cumple, el periodo no cuenta para evaluar.

## 4. Posiciones en pools que dejan de verse

Recomiendo cerrar tras **X = 15 min sin observación** (≈3 intervalos del muestreo disperso de 300 s; es mayor que los huecos normales de Base y no dispara por micro-cortes). Contabilidad conservadora en dos casos, decididos con datos del mismo instante:
- Si en esos 15 min otros pools de la misma red sí tuvieron muestras (el pool concreto desapareció): **pérdida total del coste** (comisiones incluidas). Es lo que ocurre en un rug o en un pool retirado de la API.
- Si el recolector entero estuvo parado (fallo de grabación, no del mercado): valorar al **último precio conocido menos una penalización de salida** (slippage máximo configurado) y marcarlo "cierre por hueco del recolector", y no contar esa posición en el go/no-go si supera el 5 % de las entradas.
Justificación: asumir el último precio sin más premia estrategias que compren en pools que dejan de verse; pérdida total en todos los casos penaliza fallos de infraestructura que no son del mercado. Se aplica igual a todas las estrategias y a `random_eligible`, fechada antes de evaluar. Toca `max_hold` del preregistro solo como regla de contabilidad; no cambia los criterios go/no-go.

## 5. Con y sin reiniciar

- **Sin reiniciar:** el simulador/replay (regla de cierre, métrica de cobertura), cualquier script de diagnóstico sobre copias de la base, y evitar el sueño del Mac (cargador, `caffeinate`, ajustes de energía) sin tocar el proceso.
- **Obliga a reiniciar:** subir/quitar el tope, los niveles, la prioridad y los intervalos (están en memoria o en configuración leída al arrancar). Un reinicio pierde el seguimiento. Antes de reiniciar conviene un cambio pequeño de código que reconstruya el seguimiento desde la base de datos al arrancar (pools con última muestra reciente y edad dentro del límite) y reinicie de una vez. Coste de reiniciar ahora es bajo: los 297 pools actuales son sobre todo ruido y salen del tope en ~11-oct 18-19 UTC [S], pero hay que reiniciar con el arreglo, no antes.
- Impacto en datos: el periodo previo tiene 85 % de pools elegibles con cobertura insuficiente. Si se arregla, las entradas anteriores no son comparables; si cuenta o no para las "4+ semanas" del go/no-go lo decide el usuario (el consejo no puede cambiar esos criterios).

## Recomendación

1. Parar la causa raíz: sustituir el tope FIFO de 300 por prioridad por niveles (A sin expulsión), con estado persistido para sobrevivir reinicios.
2. Evitar el sueño del Mac (ahora duerme con batería) o mover el recolector a una máquina siempre encendida.
3. Medir el límite real de GeckoTerminal y ajustar intervalos al presupuesto medido, no al nominal.
4. Regla de cierre a 15 min sin observación con las dos contabilidades descritas, fechada antes de evaluar y aplicada a todas las estrategias.
5. Publicar la métrica de cobertura diaria y no evaluar periodos que no cumplan el umbral.

## Lo que no sé

- El límite exacto de GeckoTerminal sin clave (no verificado en documentación oficial; el medido es más bajo que 30/min) ni si otros procesos de esta IP lo consumen.
- Que el sueño del Mac sea la causa de las horas muertas (probable, no probado).
- Límites de Birdeye y máximo de direcciones de DexScreener/Jupiter.
- Cuántos pools de Solana "elegibles" lo son de verdad (liquidez teórica de bonding curve ~2 400 $).
- Los valores X = 15 min, 180 s y 90 % son mi propuesta, no están calibrados.
