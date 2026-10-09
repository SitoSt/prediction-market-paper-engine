# Entorno de investigación de meme coins (paper) — diseño

Fecha: 9 de octubre de 2026. Estado: pendiente de revisión del usuario.

## Objetivo

Un entorno para explorar las meme coins que van apareciendo, probar ideas de entrada y salida con datos reales grabados y saber, con costes y riesgos explícitos, cuáles sobreviven. La versión 1 es **solo paper y solo lectura**. Los agentes de IA (Jev, un LLM o ambos) entran en la versión 2 como proveedores de señal y deben superar a las reglas de referencia.

Éxito de la V1: poder grabar pools nuevos, reproducir lo grabado, simular entradas y salidas con slippage, comisiones y una tasa de rugs explícita, y obtener un informe que compare cada estrategia con una línea nula aleatoria.

## Fuera de alcance (V1)

- Wallets, claves privadas, firma o envío de transacciones, endpoints de trading real.
- Agentes de IA y llamadas a modelos (V2).
- Market making o HFT de milisegundos: las fotos son de resolución de minutos y la conexión doméstica no compite en ese carril.
- Trades individuales o seguimiento de wallets (posible extensión posterior con un endpoint por pool).

## Documentos que mandan

Petición humana actual > esta especificación > el plan que se escriba a partir de ella. Heredan las restricciones de `2026-10-08-paper-market-engine-design.md`: determinismo, ningún resultado se da por rentable, no hay escalado automático de riesgo.

## Datos

Fuentes públicas sin credenciales, comprobadas desde la red del usuario el 9-oct-2026:

- **GeckoTerminal** (`/api/v2/networks/{red}/new_pools`): unos 20 pools nuevos por página con precio, liquidez (`reserve_in_usd`), FDV, fecha de creación, compras y ventas por ventanas de 5 min a 24 h y volumen.
- **DexScreener** (`/latest/dex/pairs/{red}/{par}`, `/latest/dex/search`): cubre también la cadena `robinhood`. No tenía aún un pool recién creado, así que su cobertura llega con retraso.

Límites de uso de ambas APIs **no medidos todavía**: la primera tarea del plan es medirlos y fijar la cadencia de sondeo por debajo.

Cadenas iniciales configurables; por defecto Solana y Base.

## Arquitectura

Un segundo venue `memecoin` en el mismo paquete, sin tocar el pipeline de Polymarket.

```text
src/prediction_engine/memecoin/
  collector.py     sondeo de APIs, fotos de pools, reintentos con backoff
  models.py        PoolSnapshot, PoolRef, MemeFill, MemePosition (Pydantic estricto, Decimal)
  simulator.py     ejecución AMM: impacto, comisiones, latencia, rugs
  ledger.py        posiciones en unidades de token con coste en USD
  strategies/      new_pool_momentum, random_eligible, no_trade
  labels.py        etiquetas a posteriori (retornos, rug)
  replay.py        reproducción de fotos en orden de recepción
src/prediction_engine/analysis/calibration.py   Brier, log loss, curva de fiabilidad
```

Se reutilizan: base SQLite y migraciones, orden de replay por recepción, informe, comparador y registro de estrategias, y la regla de ejecución diferida por latencia. El ledger binario actual no se reutiliza (asume pares que pagan 1 al resolverse).

## Recolector

- Sondeo a intervalos: descubrimiento de pools nuevos por red, y muestreo de cada pool desde su aparición con cadencia decreciente (más densa la primera hora). Cadencias configurables y limitadas por los límites medidos.
- Cada foto se guarda **cruda** con fuente, hora de recepción y hora del proveedor si existe. Solo lo conocido en ese instante. Duplicados por clave estable se omiten.
- Fallos de red o de formato: reintento con backoff, registro del fallo y continuación; una fuente caída nunca para el recolector. Respuestas mal formadas se guardan como `malformed`.
- Las etiquetas no se calculan durante la decisión: se derivan después de fotos posteriores (precio y liquidez a 5, 15 y 60 min; rug = desplome de liquidez por encima de un umbral configurable).

## Simulador de pools

Suposiciones, todas visibles en el informe:

1. Pool de producto constante. La reserva del lado de cotización se aproxima como `reserve_in_usd / 2`; el impacto de una orden de tamaño `s` sale de esa reserva. Es una aproximación porque la foto no da reservas exactas.
2. Costes por operación configurables: comisión del DEX, comisión de red o prioridad en USD fija, tolerancia de slippage (la orden se rechaza si el impacto la supera).
3. Latencia en segundos: la orden se ejecuta con la primera foto recibida en o después de `decisión + latencia`, con la misma regla que el venue de Polymarket. Las órdenes pendientes al terminar la sesión no se ejecutan.
4. Tasa de honeypot/rug configurable: fracción de entradas no vendibles, asignada de forma determinista con una semilla derivada del id del pool y la configuración. Si la liquidez se desploma en fotos posteriores, la salida se ejecuta al precio hundido. El informe muestra la tasa usada y una sensibilidad (0 %, 5 %, 20 %).
5. Marcado de posiciones al precio de venta simulado (con impacto), no al precio medio.

Ledger propio en tablas nuevas (migración v7): fotos de pools, operaciones, posiciones. Las cifras monetarias usan `Decimal` con el contexto de 50 dígitos ya establecido.

## Estrategias de referencia

Son referencias, no recomendaciones.

- `new_pool_momentum`: filtros de edad y liquidez mínimas; entrada cuando las compras superan a las ventas y el precio sube entre umbrales; salida por take-profit, stop-loss o tiempo.
- `random_eligible`: misma elegibilidad y mismas salidas, entrada al azar con semilla de la configuración. **Es la línea nula**: una estrategia que no la supere no tiene edge demostrado.
- `no_trade`: referencia trivial.

Ids de oportunidad derivados del contenido, sin reloj, como el resto de estrategias. Umbrales calibrados en un periodo y evaluados en otro posterior no visto.

## Evaluación e informe

Reutiliza la estructura del informe actual: muestra y rango de fechas con avisos de muestra insuficiente, rendimiento neto por operación, **distribución completa incluida la cola de pérdidas**, tasa de rugs, costes (comisiones, impacto), sensibilidad a latencia y a tasa de rugs, y suposiciones. No se calcula Sharpe con muestras insuficientes. El comparador enfrenta estrategias en el mismo rango y en el orden pedido, sin elegir ganadora.

## Juicios (formato para la V2)

La V1 solo define el formato; no llama a ningún modelo.

- Tabla `judgments`: modelo, versión del modelo, preguntas, respuestas con probabilidades, latencia, hash del estado, hora de cálculo.
- Los juicios se calculan en lote sobre fotos ya grabadas (función pura del estado grabado) y se almacenan como eventos. El replay los lee; no hay llamadas a APIs en el replay y el resultado es determinista.
- Un juicio solo puede usar información anterior a la hora de su foto.
- `analysis/calibration`: Brier, log loss y curva de fiabilidad por pregunta contra las etiquetas. Es el criterio para decidir si un modelo aporta algo.
- El comparador evaluará reglas, reglas con juicio y reglas con juicio solo con confianza suficiente, con los mismos datos y costes.

Las reglas del proyecto se mantienen: un modelo nunca emite órdenes ejecutables; decide la estrategia determinista y el riesgo tiene veto absoluto.

## Pruebas

- Fixtures con respuestas reales de las APIs, guardadas en `tests/fixtures/memecoin/`.
- Simulador con cálculos a mano (impacto, comisiones, rechazo por slippage, rug, latencia).
- Replay: mismas entradas y configuración dan la misma salida; cambiar latencia, comisión o liquidez cambia el resultado; equivalencia entre lo grabado y lo reproducido.
- Recolector con fallos de red, formato y duplicados inyectados. Ninguna prueba usa la red.
- `ruff` sin avisos nuevos; suite completa verde.

## Riesgos y cuestiones abiertas

- Límites de las APIs sin medir; la cadencia de sondeo depende de ello.
- Cobertura con retraso de DexScreener: GeckoTerminal es la fuente principal para pools nuevos.
- La aproximación de reservas limita la precisión del impacto en pools muy finos; el informe lo declara.
- La tasa de rug es una suposición, no una medida; se reporta con sensibilidad.
- Una muestra de pocos días no permite conclusiones; el informe lo avisa.
- Aspectos legales y fiscales de operar en real desde España quedan fuera de la V1 (paper) y requieren revisión aparte antes de cualquier fase real.
