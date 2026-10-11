# Preregistro de la capa de agentes (rules), fijado el 11-oct-2026

Mismo espíritu que `memecoin-go-no-go.md`: lo que sigue se fija **antes** de evaluar y no se ajusta después. Cambiar algo exige un commit aparte con motivo y una versión nueva del proveedor (`rules` v2); la evaluación de la versión nueva empieza solo con datos posteriores a ese commit.

## Qué se evalúa
`agent_gated_rules` (v `1+1`): mismas reglas de elegibilidad y salida que el resto; entra si `rug_risk <= 0,35` y `enter >= 0,5`. Pesos de `rug_risk` y umbrales son los del código en el commit de este documento. No se han ajustado con ningún dato.

## Comparaciones
`agent_gated_rules` frente a `new_pool_momentum` (¿aporta algo el filtro?), `random_eligible` (la línea nula) y `no_trade`. Mismos pools, periodo, costes y `rug_rate` en 0,10 y 0,30.

## Datos de evaluación
Datos de evaluación: solo snapshots recibidos después de 2026-10-11T11:12:46Z (UTC). Los anteriores sirven únicamente para pruebas de humo, no para el veredicto. Antes de evaluar se hace copia con `sqlite3 data/memecoin.db ".backup copia.db"`.

## Criterios
Los de `memecoin-go-no-go.md` sin cambios (500+ entradas, 4+ semanas, intervalo bootstrap del 95 % de la diferencia con `random_eligible` que excluya cero, rug 0,10 y 0,30, latencia doble, cola de pérdidas, estabilidad por mitades). Criterio adicional para esta capa: para decir que el filtro aporta, `agent_gated_rules` debe superar también a `new_pool_momentum` con el mismo criterio de intervalo; si solo iguala a momentum, el filtro no aporta.

## Fecha más temprana de veredicto
Cuatro semanas completas tras 2026-10-11T11:12:46Z (es decir, no antes de 2026-11-08T11:12:46Z) y al menos 500 entradas simuladas de `agent_gated_rules`. Antes de eso, ninguna conclusión.

## No cuenta como evidencia
Pruebas de humo, resultados con datos recibidos antes de 2026-10-11T11:12:46Z, ajustes de pesos o umbrales tras ver resultados, o menos de 500 entradas.
