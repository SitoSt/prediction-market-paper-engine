# Consejo del 11-oct-2026 (2.ª ronda): universo de monedas medianas/grandes con 0,2 SOL (informe común)

Solo paper. Nada de modo live, wallets, claves ni firmar órdenes (CLAUDE.md). El consejo investiga y recomienda; no cambia código ni commitea.

## Decisión del usuario (11-oct-2026, palabras textuales)
"el dinero que yo pondré será, para empezar, 0,2 solanas. Si vamos a monedas pequeñas recién creadas o por monedas grandes o medianas, yo diría que las grandes o medianas, porque con las recién creadas siempre es el mismo patrón: pum, disparo hacia arriba nada más crearlas y empiezan a bajar hasta cero." Acepta recoger datos nuevos y aprender cosas nuevas. Cazar monedas al vuelo nada más crearse queda **aparcado** (carrera de bots de sub-segundo; nosotros hacemos polling y GeckoTerminal cachea 30 s). No reabrir.

No se discute la decisión. Se pide cómo hacerla bien. **Decir con claridad en el informe que cambiar de monedas no trae por sí solo ventaja.**

## Lo que NO se reabre (sigue vigente de `2026-10-11-decision-record.md` y su Enmienda 1)
Operador en directo en servidor 24/7 que vigila primero sus posiciones; procedimiento de posiciones no vistas; contabilidad en SOL; parada automática al 20 % de caída; bootstrap por bloques; despliegue; la medición previa solo vale como humo. Spec vigente: `docs/superpowers/specs/2026-10-11-live-paper-operator-v2-design.md`.

## Lo que cambia y hay que decidir
1. **Estrategias de entrada** para este universo. `RulesProvider` (liquidez <10k, edad <600 s, etc.) y `new_pool_momentum` están pensadas para pools nuevos: en un pool consolidado casi todo saca la puntuación base. Único antecedente: backtest exploratorio del 10-oct (`docs/research/memecoin-data-sources-spike-2026-10-10.md`, sección "Giro a monedas consolidadas"): ruptura y caída no batieron al azar, el neto ≈ −coste (15 pools, sesgo de supervivencia, no es evidencia). Proponer candidatas razonables (incluida la nula `random_eligible` sobre el mismo universo) y decir cuáles tienen alguna razón de ser.
2. **Plan de operación** (D2 estaba calibrado para pools nuevos: stop −20 %, parcial +50 %, techo +300 %, 30 min). Re-derivar horizonte y niveles para monedas consolidadas. Estimar cuántas entradas por semana salen y si las 4 semanas/500 entradas son realistas.
3. **Capital 0,2 SOL** (≈ 22 USD con SOL ≈ 109 USD [V en el consejo anterior]). La conclusión "una apuesta a la vez" del spec se apoya en (a) comisión de red 0,05 USD en la regla tamaño ≥ 200 × comisión y (b) contar el rug como pérdida total en el presupuesto de riesgo. En consolidadas (b) pesa mucho menos. **Verificar en fuente primaria el coste real de un swap pequeño en Solana** (comisión base + prioridad típica + posibles rent/ATA/tip) y concluir si 0,2 SOL funciona repartido o no. Cualquier cambio de supuestos se fecha antes del corte y se aplica a todas las estrategias.
4. **Universo sin sesgo de supervivencia:** una **regla aplicada en cada momento** (edad mínima, liquidez, volumen, no stable/SOL, etc.), nunca una lista elegida por el volumen de hoy. Fuente de descubrimiento y su coste en peticiones (la página 10 de `/networks/solana/pools?sort=h24_volume_usd_desc` dio 429). Qué muestreo hace falta para operar horizontes de horas.
5. **Preregistro nuevo** para este universo (el `memecoin-go-no-go.md` está fijado para pools nuevos y **no se cambia**). Proponer qué fijar a priori; lo aprueba el usuario antes de ver datos.

## Reglas del consejo
- Cada agente trabaja solo con este informe y escribe su propio fichero en `docs/research/council/`. No edita código, ni toca `data/`, ni el recolector en marcha, ni los ficheros sin versionar del usuario, ni hace `git commit`/`push`.
- **Fuentes primarias con URL.** Marca cada afirmación importante: [V] verificada en una fuente que has leído, [S] suposición o de memoria. No inventes cifras.
- Español claro y corto (máx. ~2 páginas). Termina con "Recomendación" concreta y "Lo que no sé".
- El consejo **no puede**: aprobar el spec escrito, autorizar `git push`, relajar paper-only/sin claves, ni cambiar los criterios go/no-go ya fijados.
- Si recomiendas un cambio, di cómo se aplica por igual a todas las estrategias y se fecha antes de evaluar.
