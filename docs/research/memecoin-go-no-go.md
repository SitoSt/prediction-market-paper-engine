# Criterios go/no-go de meme coins, fijados antes de mirar datos (9-oct-2026)

Preregistro: estos criterios se escribieron **antes** de tener datos suficientes y no se ajustan después de ver resultados. Cambiarlos exige un commit aparte con motivo, anterior a la evaluación.

Cualquier fase con dinero real es una decisión separada, con revisión fiscal profesional y confirmación de los términos de datos. Este documento solo decide si merece la pena seguir investigando.

## Para declarar "go a seguir investigando con más rigor" (todas)

1. **Muestra mínima:** al menos 500 entradas simuladas de la estrategia, repartidas en 4 o más semanas y en más de un régimen de mercado, con el periodo de evaluación fijado antes de mirarlo y disjunto del de calibración.
2. **Edge frente a la línea nula:** el PnL neto por entrada de la estrategia es estrictamente mayor que el de `random_eligible` en los mismos pools y periodo, con un intervalo de confianza bootstrap del 95 % de la diferencia que excluye cero.
3. **Costes y rugs incluidos:** el resultado se mantiene positivo con `rug_rate` en 0,10 **y** 0,30, con la latencia configurada y con el doble de latencia. Los tokens no vendibles cuentan como pérdida total.
4. **Cola de pérdidas:** pérdida máxima simulada por posición no superior al 100 % del tamaño de la orden (sin apalancamiento) y drawdown máximo de la cartera paper inferior al 30 % del capital inicial en todo el periodo.
5. **Estabilidad:** el signo del resultado es el mismo en cada mitad temporal del periodo de evaluación.

## "No-go" (cualquiera basta)

- Cualquier criterio anterior incumplido.
- La diferencia con `random_eligible` incluye cero o es negativa.
- El resultado depende de un único día, token o pool (quitando el mejor 5 % de posiciones deja de ser positivo).

"No-go / seguir recogiendo datos" es un resultado válido y esperable.

## Qué no cuenta como evidencia

Un buen resultado en menos de 4 semanas, en menos de 500 entradas, sin comparar con la línea nula, o tras ajustar umbrales mirando el periodo de evaluación.
