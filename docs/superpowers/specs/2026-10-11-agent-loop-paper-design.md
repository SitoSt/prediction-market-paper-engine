# Bucle autónomo de agentes sobre meme coins de Solana (solo paper) — diseño

Fecha: 11-oct-2026. Estado: **borrador pendiente de revisión del usuario**. Precedencia: petición humana > este spec > specs anteriores (`2026-10-09-memecoin-research-env-design.md`, que reserva esta capa como "V2").

## 1. Qué se quiere

Un sistema que corra en bucle, reciba un flujo de datos casi constante de Solana y que varios agentes de IA analicen, discutan y propongan qué monedas entrar y salir, con la meta de maximizar una cartera **paper**. Más adelante, añadir redes sociales como fuente de sentimiento.

**Qué cuenta como éxito:** que la estrategia guiada por agentes supere a la línea nula `random_eligible` y a las reglas de referencia, con los criterios de `docs/research/memecoin-go-no-go.md` (500+ entradas, 4+ semanas, intervalo bootstrap que excluya cero, rug 0,10 y 0,30). "No supera al azar, no seguimos" es un resultado válido.

**Fuera de alcance:** dinero real, wallets, firma de órdenes, claves. Eso sería un proyecto separado y posterior, y solo si este sale bien.

**Decisión del usuario (11-oct):** no pagar Jev de entrada. Se deja el hueco para enchufarlo después.

## 2. Principio de diseño

**Los agentes proponen; el código decide.** Ningún agente puede abrir una posición por su cuenta. Su salida son juicios tipados que una estrategia determinista lee, y esa estrategia pasa por las mismas reglas de elegibilidad, salida, riesgo y simulación que ya existen. Así las comparaciones aíslan el valor que aportan los agentes.

## 3. Arquitectura

```
recolector (ya existe) -> meme_snapshots
                              |
                 [ proveedor de juicios ]  <- intercambiable
                   - rules   (código, gratis, determinista)   <- primero
                   - llm_*   (un modelo, ronda estructurada)   <- segundo
                   - jev     (pagado, hueco reservado)         <- después
                              |
                 meme_judgments (ya existe; guarda modelo, versión, hash del estado, latencia)
                              |
          AgentGated (estrategia determinista: lee el juicio, no llama a ningún modelo)
                              |
          is_eligible + exit_reason + MemeEngine + simulator (ya existen)
```

- **Bucle en vivo (paper):** un servicio cada N minutos toma los snapshots nuevos y elegibles, pide juicios al proveedor, los guarda y deja que `AgentGated` actúe sobre ellos. Debe ser el mismo camino que el replay: el replay lee los juicios guardados y no hace llamadas, así queda determinista. Para proveedores puros como `rules`, el replay recalcula el veredicto en lugar de leer `meme_judgments`.
- **Ronda estructurada, no charla libre.** Cada rol emite un veredicto con formato fijo (probabilidad de rug, calidad del pool, momentum, argumento en contra) y una función de código los agrega con reglas fijadas de antemano. Roles iniciales: auditor de rug, analista de pool/momentum y escéptico. Cuesta menos, se mide y evita que los agentes se contagien entre sí.
- **Sin acceso a futuro.** Un juicio solo ve el estado de su snapshot y lo anterior.

## 4. Proveedores, sin pagar al principio

Interfaz mínima: `judge(snapshot, context) -> Judgment`. Orden de construcción:

1. **`rules` (gratis, hoy).** Código que calcula las mismas preguntas con datos del snapshot (liquidez, edad, concentración si hay datos, caída reciente). Es la línea base "sin IA" de la capa de agentes: si un LLM no la mejora, no vale su coste.
2. **Claude como segundo proveedor (decisión del usuario, 11-oct).** El usuario tiene suscripciones de Claude con límites amplios y créditos de API, y no le importa el coste mientras se aprenda algo. Dos backends detrás de la misma interfaz:
   - **`claude_code` (primero):** Claude Code en modo no interactivo (`claude -p`, salida JSON con esquema), que consume la suscripción. Hay que comprobar sus límites reales y las condiciones de uso para un bucle automático; se usa una sola cuenta y no se rotan cuentas para esquivar límites.
   - **`claude_api` (después):** la API de Claude con clave propia, que consume créditos. Misma interfaz, se activa por configuración. La clave va en variable de entorno, nunca en el repo.
   - El modelo se elige por configuración y se registra en `meme_judgments`. Se empieza por un modelo pequeño y barato para el volumen y se reserva uno mayor para el escéptico o los casos dudosos.
   - Un modelo local queda como opción futura, no necesaria ahora.
3. **Jev,** cuando haya créditos. Entra como otro proveedor y se compara con los anteriores con las mismas métricas.

## 5. Presupuesto y frenos

- Tope de llamadas por hora y por día, y parada automática al superarlo.
- Preselección barata: solo se pide juicio de LLM a pools que ya pasan `is_eligible` y las reglas de `rules`.
- Cada llamada registra latencia y coste estimado en `meme_judgments`.
- Si el proveedor falla o tarda más del límite, el pool no se opera (nunca se asume un valor por defecto optimista).

## 6. Redes sociales (fase posterior, experimento aparte)

No entra en la primera versión. Cuando entre: un proveedor de "sentimiento" que se mide **por separado** (¿añade algo sobre `rules` + LLM?). Orden de prueba: fuentes gratuitas o baratas (Telegram, Reddit, enlaces sociales de DexScreener/GeckoTerminal) antes que la API de X, que es de pago. Raspar X va contra sus condiciones y no se hace. El sentimiento en meme coins está contaminado por promoción pagada, así que se parte de que puede no servir.

## 7. Evaluación

- Estrategias en la comparación: `AgentGated` con cada proveedor, `NewPoolMomentum`, `random_eligible`, `NoTrade`.
- Pre-registro antes de mirar datos: preguntas, umbrales de agregación, periodo de calibración y periodo de evaluación disjuntos. Se escribe en un documento con commit previo, como el go/no-go actual.
- Calibración: con `calibration_pairs` (ya existe) se comprueba si la probabilidad de rug del proveedor se corresponde con lo observado.
- Una entrada por pool y ejecución, como hoy.

## 8. Pasos (cada uno con su plan)

1. Interfaz de proveedor + `rules` + `AgentGated` + registro de juicios en el flujo real y en replay. Sin LLM.
2. Pre-registro de preguntas y criterios; correr `rules` sobre datos grabados como línea base.
3. Primer proveedor LLM con ronda estructurada y presupuesto; comparar con `rules`.
4. Bucle en vivo paper continuo con frenos de coste.
5. Experimento de sentimiento social.
6. Jev como proveedor, si compensa.

## 9. Riesgos conocidos

- Con pocas entradas, un buen resultado puede ser suerte; por eso los criterios de muestra mínima no se relajan.
- Un LLM puede inventar datos del token: solo recibe campos del snapshot, nunca se le pide que "busque" ni recuerde.
- El recolector actual no sobrevive a un reinicio del Mac y pierde el seguimiento de pools al reiniciarse.
- Hay riesgo de sobreajuste si se ajustan preguntas mirando el periodo de evaluación.

## 10. Preguntas abiertas

- Resuelta: el primer LLM es Claude (Claude Code primero, API después). Queda por medir el límite real de `claude -p` en un bucle continuo.
- ¿Cada cuántos minutos corre el bucle? Depende de cuánto tarde un pool en perder su ventaja; se mide con los datos que ya hay.
