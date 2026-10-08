# Diseño: recolector y simulador paper para mercados de predicción

## Objetivo y contexto

Construir una aplicación pequeña que permanezca ejecutándose en un servidor, recoja datos públicos recientes de mercados de Polymarket y mida si unas estrategias sencillas conservan rentabilidad después de costes de ejecución realistas. El primer despliegue es solo de observación y simulación: no firma ni envía órdenes reales y no promete rentabilidad. El capital de 50 € y 100 € se usa como dos escenarios de cartera paper, no como fondos conectados.

La prioridad es determinar si hay edge ejecutable con poco capital, incluyendo comisiones, liquidez, latencia y fills parciales. Si los resultados no superan criterios conservadores, el sistema debe permitir concluir “no seguir” en vez de justificar la estrategia.

## Alcance de V1

- Seguir BTC, ETH, SOL, XRP, DOGE, HYPE y BNB en mercados cripto Up/Down de cinco minutos de Polymarket, cuando existan y sean descubribles mediante la API.
- Recoger descubrimiento/metadata del mercado, libro de órdenes, cambios del libro, últimas operaciones, estado y resolución.
- Recoger el precio de referencia y TWAP de Chainlink que corresponda al mercado. La fuente de datos que requiera credenciales se configura como secreto local; no se guardan claves en la base ni en Git. Los feeds públicos que no necesiten autenticación siguen funcionando sin ellas.
- Guardar eventos originales con sus timestamps del proveedor y de recepción local para que los resultados se puedan reproducir y auditar.
- Ejecutar dos estrategias paper intercambiables: (1) complete-set en Polymarket y (2) señal direccional de momentum sobre el activo subyacente, solo como benchmark experimental y no como arbitraje garantizado. El complete-set se activa solo en mercados binarios cuyas reglas y payout se hayan validado; las señales de momentum son hipótesis configurables, no una recomendación de inversión.
- Calcular fees con la metadata/tasa por mercado vigente. No asumir una comisión fija universal.
- Simular carteras paper de 50 € y 100 €, con control explícito de conversión de moneda si se reporta en EUR; las magnitudes nativas del venue se conservan.
- Producir resúmenes legibles de actividad, coste, fills, exposición y PnL marcado y realizado.

## Fuera de alcance

- Envío, firma o cancelación de órdenes reales; soporte de claves privadas o custodia.
- Kalshi, Jupiter, mercados Solana, arbitraje lógico entre mercados y matching automático entre venues.
- Decisiones de trading tomadas por un LLM.
- Escalado automático de capital o de riesgo.
- Afirmar que siete activos o dos estrategias tienen edge probado; el motor debe poder mostrar que no lo tienen.

## Enfoques considerados

1. **Solo recolector.** Menos componentes y riesgos, pero no responde si el edge sobrevive a costes y fills.
2. **Recolector + replay + simulador paper (elegido).** Mantiene una sola aplicación, registra evidencia reproducible y simula ejecuciones bajo los mismos límites que usará la estrategia.
3. **Añadir ejecución real desde el inicio.** Rechazado para V1: aumenta el riesgo operativo y no aporta evidencia necesaria para decidir si el edge existe.

## Arquitectura

Aplicación Python modular y asíncrona, inicialmente ejecutable como un único proceso:

- `domain`: tipos validados para mercados, eventos, libros, oportunidades, intents, fills, posiciones, fees y runs.
- `feeds` / `venues`: descubrimiento y adaptadores de datos de Polymarket; reconexión, heartbeat, límites, timestamps y normalización.
- `storage`: SQLite inicialmente, guardando eventos crudos y tablas indexadas para consulta/replay. Persistencia transaccional y migraciones versionadas.
- `strategies`: interfaz determinista que consume eventos y produce cero o más intents; implementación completa-set y benchmark momentum configurables.
- `execution`: simulador paper que consume estado del libro y genera fills parciales o nulos.
- `risk`: límites de tamaño, exposición por mercado y total, pérdida diaria/drawdown, liquidez, edge mínimo, antigüedad de cotización y latencia; circuito de parada y kill switch.
- `replay` / `analysis`: reproducir eventos por timestamp y generar métricas comparables.
- `config` / `cli`: modo `record`, `replay` y `report`, paper por defecto y configuración por variables de entorno/archivo local.

No se separa en microservicios. Una caída del feed no debe borrar datos ya escritos ni crear fills nuevos; al volver, se resincroniza el libro con snapshot antes de procesar deltas.

## Datos y almacenamiento

Entidades principales:

- `Market`: id/token ids, título, outcomes, reglas, activo, ventana temporal, status, tick size, mínimo y metadatos de fees.
- `MarketEvent`: tipo, payload original, timestamp del proveedor, timestamp de recepción, secuencia/event id y versión de esquema.
- `OrderBookSnapshot` y `BookDelta`: bids/asks por nivel con precio y tamaño, token/outcome, secuencia y origen.
- `ReferencePrice`: símbolo, proveedor, precio spot/TWAP, timestamp del proveedor y recepción.
- `Opportunity`: estrategia/versión, mercado, snapshot/evento causal, precios, profundidad, tamaño calculado, edge bruto/neto y costes desglosados.
- `OrderIntent`: lado, outcome, cantidad, límite de precio, instante de decisión, vigencia y restricciones de riesgo.
- `Fill`: cantidad, nivel/precio, latencia asumida/observada, fee y si fue total/parcial/sin fill.
- `Position` / `Trade`: exposición, coste base, resolución, PnL realizado y marcado.
- `StrategyRun`: configuración/versiones, bankroll simulado, intervalo, métricas y motivo de parada.

Los eventos de origen no se sobrescriben; datos normalizados pueden reconstruirse desde ellos. Horas en UTC internamente. La interfaz/reportes pueden mostrar hora local y EUR. Retención configurable para que el servidor pueda limitar el crecimiento sin perder agregados de resultados.

## Estrategias y reglas de señal

### Complete-set

En un mercado binario validado, comprar YES y NO paga 1 unidad al resolverse si se adquiere una unidad completa de cada outcome. La comparación se hace por tamaño ejecutable `q`, consumiendo asks por nivel:

`net_edge(q) = q × payout_por_par − coste_asks(q) − fees(q) − coste_de_ejecución(q) − reserva_de_riesgo(q)`

La oportunidad solo pasa si ambos tokens tienen libro fresco, mercado abierto y reglas/payout confirmados; hay tamaño suficiente en ambas patas; y net edge supera el umbral configurado tras los costes. Las dos patas se simulan con latencias independientes. Si solo llena una, la posición desnuda queda expuesta y el riesgo registra la pérdida potencial; no se la cuenta como arbitraje completado.

### Momentum benchmark

Una regla inicial configurable compara el cambio de precio de referencia/TWAP durante una ventana con un umbral, espera la latencia configurada y toma el outcome correspondiente solo si el precio y el mercado siguen válidos. No se fija un umbral como rentable. Se evalúa en replay con separación temporal de calibración y evaluación, para evitar escoger parámetros mirando el resultado de prueba. La estrategia se incluye por el trabajo de datos previo como benchmark comparativo; puede deshabilitarse desde la configuración.

## Modelo de ejecución paper

- Las compras consumen asks visibles a través de niveles para simular una orden taker de tamaño limitado. Precio medio y fill salen de la profundidad disponible, no del mejor ask solamente.
- Se desplaza el instante de ejecución según latencia configurable y, cuando haya timestamps suficientes, latencia observada. Se usa el estado del libro de ese instante; no se reutiliza una cotización ya obsoleta.
- Si la liquidez es menor que la orden, el fill es parcial. La cantidad restante expira o se cancela al terminar su vigencia configurada; V1 no presume que una orden pasiva vaya a llenarse.
- Se conservan libro al detectar, libro al simular ejecución, niveles recorridos, latencia, cantidad no ejecutada, fees y motivo de rechazo.
- Fee model específico por mercado y lado/tipo de ejecución conforme a la metadata vigente; registrar fórmula, tasa y versión utilizadas. Si faltan datos de fees, no abrir simulación con edge positivo asumido: marcar como coste desconocido/rechazar.
- Slippage se mide por consumo de profundidad y movimiento entre decisión y ejecución. No añadir doble penalización ficticia por encima del precio ejecutado; cualquier reserva por riesgo se muestra separada.
- Los fills del simulador son estimaciones, no fills observados. Los informes distinguirán claramente PnL bruto, fees, slippage, ejecución incompleta, PnL neto y markout posterior.

## Riesgo y controles

Cada run tiene cartera paper independiente y límites configurables: tamaño máximo por orden, exposición por mercado, exposición agregada, pérdida diaria, drawdown, edge neto mínimo, liquidez mínima, máximo spread/slippage, máximo retraso y edad máxima de datos. Cualquier dato stale, feed no sincronizado, reglas desconocidas, fee ausente o límite excedido bloquea nuevas órdenes simuladas y deja una razón auditable. El kill switch detiene intents inmediatamente. Ninguna configuración de V1 puede habilitar endpoint de trading real.

## Operación y despliegue

El mismo artefacto corre localmente y en un servidor 24/7. Configuración separada de secretos; ejemplo de configuración sin credenciales; logs estructurados; reconexión con backoff, health/heartbeat y cierre limpio; SQLite en volumen persistente con copias de seguridad documentadas. Reinicio recupera el estado registrado y vuelve a sincronizar snapshots. No se suben credenciales al repositorio.

## Métricas y reportes

Por oportunidad: edge bruto/neto, profundidad, coste por fee/slippage, retraso, vida de señal, fills, parte no ejecutada y markout. Por run/cartera: oportunidades vistas/ejecutables, fill rate, tasa de parciales, PnL realizado y marcado, EV neto por operación, drawdown, peor pérdida, exposición máxima, utilización de capital, frecuencia y tiempo en posición. Sharpe solo se reporta con periodo y frecuencia definidos y se etiqueta como descriptivo, no como evidencia suficiente.

## Validación y criterios de decisión

- Verificar reconciliación de libro tras snapshot/deltas, persistencia/reinicio, cálculo de fees y replay determinista sobre los mismos eventos.
- Comparar paper con replay fuera de muestra y mostrar sensibilidad a latencia, spread, profundidad y una reserva de ejecución adversa.
- No habilitar live por superar un umbral aislado. Antes de considerar cualquier fase real se requerirá un periodo paper predefinido, muestra suficiente en días/mercados distintos, PnL neto positivo fuera de muestra tras escenarios conservadores, drawdown dentro del presupuesto, resultados no dominados por uno o dos casos, y revisión explícita humana de restricciones de venue, acceso desde España, fiscalidad y operación segura.
- Si no hay tamaño ejecutable rentable, si la oportunidad desaparece al aplicar fill/latencia/fees, o si la evidencia es insuficiente, el resultado es no-go/paper extendido. La estrategia se pausa o se descarta; nunca se aumenta capital para compensar una ventaja no demostrada.

## Riesgos y preguntas abiertas

- La disponibilidad actual de mercados por activo puede variar; el descubrimiento debe tolerarlo sin marcar un activo ausente como error fatal.
- Los feeds de referencia que requieran credenciales pueden necesitar configuración manual. Hasta entonces, se registra el libro público y se informa que la estrategia que depende de Chainlink/TWAP está inactiva.
- Una simulación de libro visible no reproduce prioridad de cola, cancelaciones ajenas, outages, wallet funding, resolución disputada o restricciones geográficas; por tanto, paper es un filtro, no una garantía de ejecución live.
- Los supuestos concretos de latencia, vigencia de intent, umbrales, periodos de evaluación y criterios estadísticos se fijarán en el plan y configuración versionada; los reportes deben exponerlos.
- Este diseño cubre Polymarket para V1. El estudio comparativo de Kalshi, Jupiter y alternativas permanece como research antes de ampliar venues.

## Decisiones

1. V1 combina recolección, replay y paper execution; no incluye trading real.
2. V1 sigue hasta siete activos crypto de Polymarket y omite aquellos sin mercado/feed disponible.
3. V1 instrumenta complete-set y un benchmark momentum, ambos deterministas y parametrizables.
4. SQLite y un proceso asíncrono modular bastan para el primer servidor; no microservicios.
5. Credenciales de solo lectura se mantienen fuera de Git; ausencia de un feed autenticado desactiva esa estrategia de forma explícita.
