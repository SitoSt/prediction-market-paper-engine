# Operador paper en directo v2 (meme coins de Solana) — diseño

Fecha: 11-oct-2026. Estado: **borrador revisado con la Enmienda 2 (secciones marcadas «Enm. 2»), pendiente de revisión del usuario**. Solo paper: sin modo live, wallets, claves ni firma de órdenes (`CLAUDE.md`). Parte de `docs/research/council/2026-10-11-decision-record.md` (incluida la enmienda 1) y de `docs/research/entries-diagnosis-2026-10-11.md`. Precedencia: petición humana > este spec > specs anteriores (`2026-10-09-memecoin-research-env-design.md`, `2026-10-11-agent-loop-paper-design.md`).

## 0. Resumen en lenguaje llano (para revisar)

Hoy el sistema graba datos y luego, aparte, simula compras sobre lo grabado. Eso falló: el simulador no sabía qué tenía comprado, el recolector dejó de mirar monedas y el Mac se dormía. La versión 2 funciona de otra manera:

- Un **operador** que corre sin parar en el servidor Ubuntu, con una **cartera de prueba en SOL** (empieza con **0,2 SOL**, sin dinero real). **Enm. 2:** opera con monedas **medianas o grandes ya consolidadas**, no recién creadas.
- Mira **primero lo que tiene comprado**, y después busca monedas nuevas. Si una moneda deja de verse, **no la da por perdida**: reintenta, mira una segunda fuente, intenta una venta simulada y solo reconoce la pérdida si se confirma.
- Cada compra tiene un **plan escrito antes de comprar**, igual para todas las estrategias: cuánto, cuándo cortar pérdidas, cuándo vender la mitad y cómo dejar correr el resto.
- El dinero se reparte por **riesgo**, no por número de plazas. Si la cartera cae un 20 %, se para sola.
- Varias estrategias (la de azar, momentum, la del filtro de riesgo y "no hacer nada") corren **a la vez sobre los mismos datos en directo** para comparar de forma justa.
- Todo lo que ve se **graba** y todo se guarda en una base de datos, de modo que pueda reiniciarse sin perder nada y una futura interfaz web pueda leerlo.
- **Enm. 2:** como las monedas consolidadas se mueven más despacio, cada compra dura **horas, no minutos**; son compras pequeñas (unos 0,025 SOL) y caben hasta 4 a la vez. Antes de comprar una moneda tiene que pasar filtros de seguridad (antigüedad, volumen constante, liquidez, comunidad mínima, sin control del creador). Eso baja el riesgo de irse a cero, pero **no promete ganar**: la ventaja solo puede venir de la estrategia y se mide contra el azar.
- Lo que no cambia: hay que esperar **4 semanas y suficientes compras** desde el arranque en el servidor. Funcionar en directo no acorta eso, y un resultado de "no gana" es válido.

## 1. Objetivo y éxito

Operar en vivo, en papel, con las reglas del consejo y medir con honestidad si alguna estrategia supera a la línea nula (`random_eligible`). Éxito técnico: el operador corre semanas sin intervención, no pierde posiciones por huecos de vigilancia (métrica de cobertura) y su resultado se puede reproducir. Éxito de investigación: veredicto go/no-go con los criterios de `memecoin-go-no-go.md` más los de la enmienda de preregistro (sección 10).

## 2. Alcance y fuera de alcance

Dentro: operador, vigilancia por niveles, fuente secundaria de verificación, motor v2 (plan, tamaño por riesgo, ventas parciales, trailing, contabilidad en SOL, parada), cartera por estrategia, persistencia y reinicio, bootstrap e informe v2, despliegue en Ubuntu.
Fuera: dinero real; interfaz web (se planifica aparte, ver roadmap; este diseño solo garantiza que pueda leer el estado, sección 5); capa de agentes con Claude (plan 2 de `2026-10-11-agent-loop-paper-design.md`); rastreador de carteras; análisis de sentimiento.

## 3. Decisiones heredadas (no se reabren aquí)

Plan de operación común (D2), capital por presupuesto de riesgo y contabilidad en SOL (D3), evaluación con retorno normalizado y bootstrap por bloques (D5), enmienda fechada y nuevo corte (D6), procedimiento de posiciones no vistas (E2). Valores numéricos: **de partida, sin calibrar, fijados a priori**; no se barren ni ajustan mirando el periodo de evaluación. Los pesos y umbrales de `rules` siguen congelados.

## 4. Arquitectura

> **Enm. 2:** con el universo consolidado (sección 9) cambian la fuente de descubrimiento (Jupiter cada 6 h) y la cadencia (GeckoTerminal cada 5 min); la tabla de presupuesto del 4.1 se pensó para pools nuevos y queda superada por la sección 9. La estructura (operador, vigilancia de posiciones primero, motor v2) no cambia.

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

  El único ritmo medido es **≈4,7 válidas/min**, pero se midió desde un Mac que se dormía y con 429 constantes; el límite real puede ser mayor y **no está verificado**. Regla escrita de antemano: el plan B **mide el límite real en el servidor antes del corte**. Si niveles 0 y 1 no caben, el recurso se elige entonces y no después de ver datos: (1) descubrimiento solo en Solana (coherente con la cartera en SOL), (2) intervalo de candidatos de 120 s, (3) ventana de candidatos más estrecha. Coste de (1): menos entradas en el registro de ventaja entre redes.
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
- Una **cartera en SOL por estrategia** (arranque 0,2 SOL, configurable; Enm. 2), con la parada automática. La cartera opera solo en **Solana** (un saldo en SOL no compra tokens de Base).
- Un **registro de ventaja** por estrategia: cada señal elegible genera una entrada de tamaño nominal **sin restricción de capital**, con el mismo plan, y se mide su retorno normalizado en ambas redes. Separa "¿hay ventaja?" de "¿qué le habría pasado a 0,2 SOL?".

## 5. Persistencia y lectura por terceros

Migración nueva de SQLite (v8): carteras, posiciones con su plan, estado de vigilancia, latido del servicio, resultados de verificación. Reglas ya existentes: dinero como texto `Decimal`, timestamps UTC con zona, contexto Decimal de 50 dígitos. El operador **solo escribe**; informes y la futura interfaz web **solo leen** (WAL permite lectores concurrentes). El servicio escribe un latido periódico para poder avisar si se para.

## 6. Plan de operación (valores de partida; Enm. 2)

Informe: `docs/research/council/2026-10-11-consolidated-plan-capital.md`. Para monedas consolidadas (derivado de la escala de 1 día, **no optimizado**; con los niveles de pools nuevos no saltaría ni un stop a 2 h): stop −10 % sobre el precio de entrada real; venta del 50 % al +15 %; el resto con trailing 10 % sobre el máximo observado y stop a break-even; techo +50 %; tiempo máximo 24 h (48 h si ya se vendió la parte). Entrada con tope de desvío. Reentrada en el mismo token solo tras 24 h de enfriamiento, igual para todas las estrategias. Evidencia débil (6 pools, ~10 días, sesgo de supervivencia). Los valores del consejo del 11-oct para pools nuevos (−20 %, +50 %, +300 %, 30 min) **ya no se usan**.

## 7. Capital (valores de partida; Enm. 2)

Capital inicial de referencia **0,2 SOL** (decisión del usuario, 11-oct). Tamaño por entrada **0,025 SOL (12,5 %)**, hasta **4 abiertas**, caja mínima 0,08 SOL, tamaño ≤ 1 % de la liquidez del pool. **Parada automática** si el equity cae un 20 % (0,16 SOL): no más entradas, se liquida lo vendible, informe. Costes modelados: comisión de red **0,0002 SOL por swap** (sensibilidad 0,00046), comisión del pool 0,5 % por lado, y el depósito de cuenta de token (≈0,00149 SOL) como caja bloqueada que se recupera al cerrar. Se sustituye la regla «tamaño ≥ 200 × comisión» (con la comisión real mide ~0,02–0,04 SOL, así que 0,2 SOL **sí** funciona repartido). Riesgo: el movimiento de precio cuenta como 50 % de hueco por posición en el presupuesto; el rug se sortea aparte, **2 % por entrada** como base (suposición, sensibilidad 0,5 % y 5 %). Un rug aislado (0,025 SOL = 12,5 %) no dispara la parada; dos a la vez (25 %) sí pueden saltarla, y se declara. No se promete no perder. Se elimina `max_open_positions`.

## 8. Posiciones no vistas (procedimiento)

1. Nivel 0 las consulta directamente cada ~30 s.
2. Tras 3 consultas seguidas sin ver el pool, empieza la **verificación**: reintentos con espera creciente y consulta a la fuente secundaria.
3. Resultados: **vuelve a verse** → sigue su plan; **muerta confirmada** (pool inexistente o liquidez ≈ 0 en ambas fuentes durante la ventana de verificación, o invendible) → pérdida total; **indeterminada** (fuentes caídas) → "en verificación", **no cuenta como pérdida**.
4. Si sigue indeterminada tras un plazo largo, se simula un **último intento de venta** contra la última liquidez conocida; si era sana y no hay evidencia de colapso, se cierra al último precio confirmado menos un **recargo conservador** (valor de partida: 30 %), marcada "no verificada", y nunca por encima de lo que esa liquidez permitiría.
5. Si cae **todo el feed** (ningún pool observado), no se castiga a las posiciones: se tratan como indeterminadas.
6. El informe muestra siempre las "no verificadas" de tres formas: pérdida total, valor recuperado y excluidas.

## 9. Universo (decidido; Enm. 2)

Decisión del usuario (11-oct): monedas **medianas o grandes consolidadas**, no recién creadas; cazar lanzamientos al vuelo queda aparcado. Informe: `docs/research/council/2026-10-11-consolidated-universe.md`.

- **Fuente:** Token API de Jupiter (gratis; sin clave 0,5 peticiones/s; conviene una clave gratuita). Cada 6 h se baja la lista, se aplica la **regla fija** y se guarda la foto completa (quién pasó y por qué, también los que luego desaparecen). Regla de partida: antigüedad ≥ 14 días, liquidez ≥ 50 k$, volumen 24 h ≥ 100 k$, sin stables/LST/acciones tokenizadas, mint y freeze desactivados, mínimo de titulares (valor exacto en el preregistro). Salen unos 100 tokens (unos 20 con etiqueta meme). Un pool por token: el más líquido en la foto. **Abierto:** limitar a etiqueta `meme` o aceptar todos los que pasen la regla (propuesta: todos, por el número de entradas).
- **Sin sesgo de supervivencia:** la regla se aplica en cada foto hacia delante; Jupiter no da listas históricas, así que hay que empezar a fotografiar cuanto antes. Los tokens que desaparecen cuentan con valor 0 si no hay precio.
- **Vigilancia:** reservas y precio desde GeckoTerminal cada 5 min (≈4 llamadas por ciclo para 100 pools, ~3 % del límite). Sustituye a la tabla de presupuesto del apartado 4.1, pensada para pools nuevos.
- **Estrategias (máx. 3 + nula):** `random_eligible` (nula, emparejada en el tiempo), `no_trade`, ruptura de 24 h y reversión tras caída. `new_pool_momentum` y `rules` **no se usan** aquí (casi todo saca la puntuación base). La capa de agentes con Claude queda para después.
- **Filtros de seguridad** (antigüedad, volumen constante, liquidez estable, holders, autoridades, concentración): cuestan 0 peticiones extra y reducen el riesgo de rug, pero **ninguno promete ganancia**.
- **Entradas:** con ~100 tokens y enfriamiento de 24 h salen decenas por semana; **500 entradas en 4 semanas es dudoso** (puede llevar 8–20 semanas). Si no se llega, el veredicto es «seguir recogiendo», no un fallo.

## 10. Evaluación y preregistro

- **Simulador v2:** enmienda **fechada en un commit aparte** antes de arrancar; no se edita `agent-loop-preregistration.md`. El **nuevo corte** es lo más tardío entre el arranque del operador en el servidor y ese commit; criterios go/no-go sin cambios; las 4 semanas y 500 entradas se cuentan desde ese corte. Los datos previos al corte solo valen como pruebas de humo.
- **Bootstrap por bloques** (día o 6–12 h), emparejado por pool, con semilla fija. **No existe en el código** y el go/no-go lo exige: se escribe y se prueba antes de evaluar.
- **Enm. 2:** este es un **experimento nuevo** con **preregistro propio** (fichero aparte, commit fechado antes del corte; `memecoin-go-no-go.md`, fijado para pools nuevos, no se toca). Propuesta del consejo en `2026-10-11-consolidated-quant-skeptic.md`: una entrada por token y ventana de bloqueo; bootstrap por bloques de día sobre la diferencia emparejada con la nula, 10.000 remuestreos, semilla fija; descarte si el IC95 incluye 0, si el neto ≤ 0 con coste base o ×1,5, si deja de ser positiva sin el mejor 5 % o un token/día aporta > 25 %, si el signo cambia por mitades o si no se sostiene con rug 0,02 y 0,05; mínimo ≥500 entradas, ≥4 semanas, ≥25 días con entradas y ≥30 tokens (ninguno > 10 %); se publica el efecto mínimo detectable (≈2–3 puntos porcentuales, mayor que el margen esperado). **Prior negativa: lo esperable es «no concluyente / no-go».**
- **Unidad:** retorno neto normalizado por entrada (rugs y no verificadas conservadoras), nunca PnL en dinero. Se reportan por separado la ventaja (registro de ventaja) y la cartera/supervivencia de 0,2 SOL, junto a `no_trade` y la nula.
- Un solo valor a priori para plan y tamaño; sin barridos sobre el periodo de evaluación; sensibilidad de rug 0,5 %, 2 % y 5 % en este universo (0,10 y 0,30 aplican solo al universo de pools nuevos).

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
- Muestra: con una cartera de 0,2 SOL y solo Solana habrá pocas entradas; por eso la ventaja se mide con el registro sin restricción de capital y en ambas redes.
- Prior desfavorable: la evidencia externa previa es negativa para meme coins nuevas (`memecoin-viability-2026-10-09.md`). "No-go" es un resultado válido.
