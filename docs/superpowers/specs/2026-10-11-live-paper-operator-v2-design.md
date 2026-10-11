# Operador paper en directo v2 (meme coins de Solana) — diseño

Fecha: 11-oct-2026. Estado: **borrador pendiente de revisión del usuario**. Solo paper: sin modo live, wallets, claves ni firma de órdenes (`CLAUDE.md`). Parte de `docs/research/council/2026-10-11-decision-record.md` (incluida la enmienda 1) y de `docs/research/entries-diagnosis-2026-10-11.md`. Precedencia: petición humana > este spec > specs anteriores (`2026-10-09-memecoin-research-env-design.md`, `2026-10-11-agent-loop-paper-design.md`).

## 0. Resumen en lenguaje llano (para revisar)

Hoy el sistema graba datos y luego, aparte, simula compras sobre lo grabado. Eso falló: el simulador no sabía qué tenía comprado, el recolector dejó de mirar monedas y el Mac se dormía. La versión 2 funciona de otra manera:

- Un **operador** que corre sin parar en el servidor Ubuntu, con una **cartera de prueba en SOL** (empieza con 1 SOL, sin dinero real).
- Mira **primero lo que tiene comprado**, y después busca monedas nuevas. Si una moneda deja de verse, **no la da por perdida**: reintenta, mira una segunda fuente, intenta una venta simulada y solo reconoce la pérdida si se confirma.
- Cada compra tiene un **plan escrito antes de comprar**, igual para todas las estrategias: cuánto, cuándo cortar pérdidas, cuándo vender la mitad y cómo dejar correr el resto.
- El dinero se reparte por **riesgo**, no por número de plazas. Si la cartera cae un 20 %, se para sola.
- Varias estrategias (la de azar, momentum, la del filtro de riesgo y "no hacer nada") corren **a la vez sobre los mismos datos en directo** para comparar de forma justa.
- Todo lo que ve se **graba** y todo se guarda en una base de datos, de modo que pueda reiniciarse sin perder nada y una futura interfaz web pueda leerlo.
- Lo que no cambia: hay que esperar **4 semanas y suficientes compras** desde el arranque en el servidor. Funcionar en directo no acorta eso, y un resultado de "no gana" es válido.

## 1. Objetivo y éxito

Operar en vivo, en papel, con las reglas del consejo y medir con honestidad si alguna estrategia supera a la línea nula (`random_eligible`). Éxito técnico: el operador corre semanas sin intervención, no pierde posiciones por huecos de vigilancia (métrica de cobertura) y su resultado se puede reproducir. Éxito de investigación: veredicto go/no-go con los criterios de `memecoin-go-no-go.md` más los de la enmienda de preregistro (sección 10).

## 2. Alcance y fuera de alcance

Dentro: operador, vigilancia por niveles, fuente secundaria de verificación, motor v2 (plan, tamaño por riesgo, ventas parciales, trailing, contabilidad en SOL, parada), cartera por estrategia, persistencia y reinicio, bootstrap e informe v2, despliegue en Ubuntu.
Fuera: dinero real; interfaz web (se planifica aparte, ver roadmap; este diseño solo garantiza que pueda leer el estado, sección 5); capa de agentes con Claude (plan 2 de `2026-10-11-agent-loop-paper-design.md`); rastreador de carteras; análisis de sentimiento.

## 3. Decisiones heredadas (no se reabren aquí)

Plan de operación común (D2), capital por presupuesto de riesgo y contabilidad en SOL (D3), evaluación con retorno normalizado y bootstrap por bloques (D5), enmienda fechada y nuevo corte (D6), procedimiento de posiciones no vistas (E2). Valores numéricos: **de partida, sin calibrar, fijados a priori**; no se barren ni ajustan mirando el periodo de evaluación. Los pesos y umbrales de `rules` siguen congelados.

## 4. Arquitectura

```
fuentes de datos (GeckoTerminal; DexScreener solo para verificar)
        |
  [Feed] descubrimiento + vigilancia por niveles + presupuesto de peticiones
        |  cada observación se GRABA primero (meme_snapshots + origen y latencia)
        v
  [Operador] flujo de observaciones -> por estrategia: señal de entrada
        |        -> Motor v2 (plan inmutable, tamaño por riesgo, ejecución simulada)
        v
  carteras en SOL (una por estrategia) + registro de ventaja (sin restricción de capital)
        |
  SQLite (estado, posiciones, planes, latido) --> informes / bootstrap / futura web (solo lectura)
```

### 4.1 Feed y vigilancia (sustituye al recolector actual)
- **Nivel 0, posiciones abiertas** (unión de todas las carteras): consulta directa cada ~30 s, antes que cualquier otra cosa. Cabe en una petición `pools/multi` (hasta 30 pools) por ciclo.
- **Nivel 1, candidatos** (pools que pasan elegibilidad o tienen señal): muestreo denso hasta que caduque su ventana de uso (tiempo máximo del plan).
- **Nivel 2, resto descubierto:** muestreo ralo. **Sin expulsión por tope**: se elimina la regla actual (`max_tracked_pools = 300`, que se llenaba en la primera hora).
- **Presupuesto de peticiones:** gestor de ritmo compartido por nivel (el nivel 0 nunca se queda sin cupo), con enfriamiento tras 429. Los niveles 0 y 1 comparten endpoint (`pools/multi`, hasta 30 pools por petición y por red), así que se agrupan en las mismas peticiones. Cuentas a la cadencia prevista:

  | Concepto | Peticiones/min |
  |---|---|
  | Descubrimiento (`new_pools`, 1/min por red) | 2 (1 si solo Solana) |
  | Posiciones abiertas, cada 30 s (≤30 pools por red) | 2 por red con posiciones |
  | Candidatos en denso, cada 60 s | 1 por cada 30 candidatos y red |
  | **Total típico** | **≈4–6** |

  El único ritmo medido es **≈4,7 válidas/min**, pero se midió desde un Mac que se dormía y con 429 constantes; el límite real puede ser mayor y **no está verificado**. Regla escrita de antemano: el plan B **mide el límite real en el servidor antes del corte**. Si niveles 0 y 1 no caben, el recurso se elige entonces y no después de ver datos: (1) descubrimiento solo en Solana (coherente con la cartera de 1 SOL), (2) intervalo de candidatos de 120 s, (3) ventana de candidatos más estrecha. Coste de (1): menos entradas en el registro de ventaja entre redes.
- **Estado persistido:** la vigilancia sobrevive a un reinicio (hoy se pierde en memoria).
- **Métrica de cobertura diaria:** porcentaje de minutos-pool de candidatos con una observación en los últimos N minutos. Un día bajo el umbral se marca o excluye de la evaluación (umbral y N a fijar en el preregistro).
- **Fuente secundaria (DexScreener):** solo para verificar monedas no vistas. Su límite de peticiones **no está verificado**; se lee su documentación oficial antes de usarla.

### 4.2 Operador
Un bucle asíncrono con un solo consumidor, como el pipeline actual: recibe observaciones ordenadas (en vivo o reproducidas), las pasa a cada estrategia (que solo propone **entradas**) y al motor. Mismo código en vivo y en replay, para que las decisiones sean reproducibles. Reloj y transporte inyectables, como ahora.

### 4.3 Motor v2
- **Plan de operación** inmutable por posición, fijado antes de comprar y guardado en cada operación: entrada, stop, objetivo parcial, trailing, techo, tiempo máximo (ver sección 6).
- **Tamaño** lo fija el motor, no la estrategia (hoy `Enter.usd` lo pone ella). Igual para todas.
- **Ventas parciales y trailing:** hoy `engine.py` cierra siempre toda la posición; se amplía.
- **Ejecución** en la observación siguiente con deslizamiento (como hoy); un stop nunca llena mejor que su nivel y un objetivo no tiene suelo.
- **Contabilidad en SOL** con el SOL/USD del mismo instante (precio nativo en SOL de los pools si el feed lo trae; **a verificar**).

### 4.4 Carteras y registro de ventaja
- Una **cartera en SOL por estrategia** (arranque 1 SOL, configurable), con la parada automática. La cartera de 1 SOL opera solo en **Solana** (un saldo en SOL no compra tokens de Base).
- Un **registro de ventaja** por estrategia: cada señal elegible genera una entrada de tamaño nominal **sin restricción de capital**, con el mismo plan, y se mide su retorno normalizado en ambas redes. Separa "¿hay ventaja?" de "¿qué le habría pasado a 1 SOL?".

## 5. Persistencia y lectura por terceros

Migración nueva de SQLite (v8): carteras, posiciones con su plan, estado de vigilancia, latido del servicio, resultados de verificación. Reglas ya existentes: dinero como texto `Decimal`, timestamps UTC con zona, contexto Decimal de 50 dígitos. El operador **solo escribe**; informes y la futura interfaz web **solo leen** (WAL permite lectores concurrentes). El servicio escribe un latido periódico para poder avisar si se para.

## 6. Plan de operación (valores de partida)

Stop −20 % sobre el precio de entrada real. Venta del 50 % al +50 %; el resto con trailing 25 % sobre el máximo observado y el stop sube a break-even. Techo +300 %. Tiempo máximo 30 min (2 h si ya se vendió la parte). Entrada con tope de desvío de precio. Evidencia débil (SEC y Solidus Labs vía resúmenes): son puntos de partida, no resultados.

## 7. Capital (valores de partida)

Tamaño = **10 % del capital inicial** (0,1 SOL con 1 SOL), que cumple `tamaño ≥ 200 × comisión de red`. La comisión de red se expresa **en SOL** (≈0,00046 SOL, equivalente hoy a la suposición prudente de 0,05 USD) para que el tamaño mínimo (≈0,09 SOL) no cambie con el precio de SOL. Riesgo abierto total ≤ 50 % del capital inicial, contando cada rug como pérdida total (hasta ~5 posiciones, normalmente 2–4; puede ser 0). Reserva de caja 40 %. Tamaño ≤ 1 % de la liquidez del pool. **Parada automática** si el equity cae un 20 %: no más entradas, se liquida lo vendible, informe; no se resetea a mitad de ejecución. No se promete no perder: un rug es un salto y puede saltarse la parada; se declara en el informe. Los parámetros viven en config; se elimina `max_open_positions`.

## 8. Posiciones no vistas (procedimiento)

1. Nivel 0 las consulta directamente cada ~30 s.
2. Tras 3 consultas seguidas sin ver el pool, empieza la **verificación**: reintentos con espera creciente y consulta a la fuente secundaria.
3. Resultados: **vuelve a verse** → sigue su plan; **muerta confirmada** (pool inexistente o liquidez ≈ 0 en ambas fuentes durante la ventana de verificación, o invendible) → pérdida total; **indeterminada** (fuentes caídas) → "en verificación", **no cuenta como pérdida**.
4. Si sigue indeterminada tras un plazo largo, se simula un **último intento de venta** contra la última liquidez conocida; si era sana y no hay evidencia de colapso, se cierra al último precio confirmado menos un **recargo conservador** (valor de partida: 30 %), marcada "no verificada", y nunca por encima de lo que esa liquidez permitiría.
5. Si cae **todo el feed** (ningún pool observado), no se castiga a las posiciones: se tratan como indeterminadas.
6. El informe muestra siempre las "no verificadas" de tres formas: pérdida total, valor recuperado y excluidas.

## 9. Universo (decisión abierta)

El motor y el operador no dependen del universo: una fuente de universo enchufable (hoy `new_pools` más elegibilidad por liquidez y edad). El 10-oct el usuario decidió evitar monedas recién nacidas e ir a medianas o grandes, con 0,2 SOL por sesión; el 11-oct habla de 1 SOL. Un primer backtest exploratorio con 15 pools consolidados no mostró ventaja sobre el azar (`memecoin-data-sources-spike-2026-10-10.md`, exploratorio, no evidencia). **Propuesta:** v2 arranca con el universo actual (nuevos pools elegibles), porque ahí están los preregistros y el recolector; un universo de pools consolidados es un experimento posterior con su propio preregistro. **El usuario decide** si prefiere invertir el orden y cuál es el capital de referencia.

**El capital no es "solo configuración":** con las reglas de la sección 7, **0,2 SOL no funciona como cartera repartida**. El tamaño mínimo viable (≈0,09 SOL por la comisión de red) sería ≈45 % del capital; el tope de riesgo del 50 % permitiría **una sola posición a la vez**, y un solo rug (pérdida total de ≈45 %) activaría la parada del 20 %. En palabras llanas: con 1 SOL caben varias apuestas pequeñas; con 0,2 SOL hay una apuesta a la vez y una moneda mala lo para todo. Con 0,2 SOL habría que bajar el mínimo (aceptando que las comisiones se coman más de cada operación) o tratarlo solo como presupuesto de sesión, no como cartera. La propuesta de este spec es **1 SOL**.

## 10. Evaluación y preregistro

- **Simulador v2:** enmienda **fechada en un commit aparte** antes de arrancar; no se edita `agent-loop-preregistration.md`. El **nuevo corte** es lo más tardío entre el arranque del operador en el servidor y ese commit; criterios go/no-go sin cambios; las 4 semanas y 500 entradas se cuentan desde ese corte. Los datos previos al corte solo valen como pruebas de humo.
- **Bootstrap por bloques** (día o 6–12 h), emparejado por pool, con semilla fija. **No existe en el código** y el go/no-go lo exige: se escribe y se prueba antes de evaluar.
- **Unidad:** retorno neto normalizado por entrada (rugs y no verificadas conservadoras), nunca PnL en dinero. Se reportan por separado la ventaja (registro de ventaja) y la cartera/supervivencia de 1 SOL, junto a `no_trade` y la nula.
- Un solo valor a priori para plan y tamaño; sin barridos sobre el periodo de evaluación; sensibilidad de rug 0,10 y 0,30 como ya pide el go/no-go.

## 11. Pruebas

Con reloj y HTTP falsos, como las suites actuales: máquina de estados de posiciones no vistas (todos los caminos de la sección 8), ventas parciales y trailing, tamaño y presupuesto (incluida la regla del mínimo y el 50 %), parada automática, presupuesto de peticiones y prioridad del nivel 0, reinicio sin pérdida de estado, equivalencia vivo/replay (mismas observaciones → mismas operaciones), y bootstrap contra casos conocidos. TDD, commits pequeños, `ruff` sin avisos nuevos.

## 12. Despliegue (Ubuntu 24/7)

Servicio con reinicio automático (Docker, ya existe un `Dockerfile` sin verificar, o systemd), estado persistido, registro de actividad, latido con aviso si se detiene, copias de la base de datos y reloj sincronizado. Cómo llega el código al servidor (copia directa o repositorio remoto; un `git push` requiere confirmación del usuario) queda por decidir. El recolector actual del Mac puede seguir mientras tanto como prueba de humo; no cuenta para evaluar.

## 13. Cómo se divide en planes (cada uno con su plan y revisión)

- **A. Motor v2** (plan, tamaño por riesgo, parciales, trailing, SOL, parada), probado en replay.
- **B. Feed y vigilancia** (niveles, presupuesto, estado persistido, cobertura, fuente secundaria).
- **C. Operador** (bucle, carteras por estrategia, registro de ventaja, persistencia v8, comando `memecoin operate`, latido).
- **D. Evaluación** (bootstrap, informe v2, enmienda de preregistro).
- **E. Despliegue** en Ubuntu.
Después: prueba funcional corta en el Mac, commit del preregistro, arranque en el servidor y nuevo corte. Orden recomendado: A y D son independientes, pero se ejecutan **uno tras otro** (un solo entorno de desarrollo, sin implementadores en paralelo); C depende de A y B; E al final. Al planificar se decide si se para el recolector del Mac antes de empezar a implementar: sus datos ya solo valen como prueba de humo, así que pararlo no cuesta nada y evita que el proceso en marcha cargue código a medias de la misma carpeta.

## 14. Riesgos y lo que no se sabe

- Límites reales de GeckoTerminal y DexScreener y sus condiciones de uso.
- Si los snapshots traen precio nativo en SOL; comisión de red real de un swap pequeño; tasa real de rug y MEV (todo el equilibrio depende de ella).
- Los valores de partida (plan, tamaño, recargo) no están calibrados; si salen mal se cambian con versión nueva y nuevo corte, no a posteriori.
- Muestra: con una cartera de 1 SOL y solo Solana habrá pocas entradas; por eso la ventaja se mide con el registro sin restricción de capital y en ambas redes.
- Prior desfavorable: la evidencia externa previa es negativa para meme coins nuevas (`memecoin-viability-2026-10-09.md`). "No-go" es un resultado válido.
