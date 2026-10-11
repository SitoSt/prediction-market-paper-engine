# Registro de decisión del consejo, 11-oct-2026

Informes de partida: `2026-10-11-brief.md`, `-trade-plan.md`, `-capital.md`, `-monitoring.md`, `-quant-skeptic.md`, más la revisión del advisor. El consejo recomienda; el spec escrito lo revisa el usuario. Solo paper. Todos los valores numéricos son **valores de partida sin calibrar**, fijados a priori: no se barren ni se ajustan mirando el periodo de evaluación.

## Conclusión central
Lo medido hasta ahora **no se puede evaluar**: el montaje de medición está roto. Las 2,5 días ya grabados valen solo como pruebas de humo. Hay que arreglar la medición, fechar el cambio y **reiniciar el reloj** de las 4 semanas y las 500 entradas.

## Hechos verificados (por el consejo o por el controlador)
1. **El Mac se duerme.** Hay 78 huecos de más de 10 min que suman ~25 de las ~41 h grabadas; el log de energía muestra "Maintenance Sleep". El recolector no vigila nada mientras duerme. [V, consulta del controlador a la copia de datos]
2. **El tope de 300 pools se llena con los pools de la primera hora** y no se libera hasta ~24 h después, así que los pools nuevos (p. ej. p59/p60/p62) casi no se vigilan. Solo hubo vigilancia densa en dos cohortes (9-oct 18 h y 10-oct 18 h). [V, informe de vigilancia]
3. Del total de pools elegibles, el 85 % tuvo un hueco de más de 10 min en sus primeros 30 min elegibles, y unos 500 no tuvieron ninguna muestra posterior. [V]
4. El simulador tiene un máximo fijo de 3 posiciones y no cierra posiciones que ya no ve. [V, diagnóstico previo]
5. **No existe ningún bootstrap en `src/` ni en `tests/`** (grep del controlador), aunque `memecoin-go-no-go.md` lo exige. Hay que escribirlo antes de cualquier veredicto. [V]
6. No se pudo confirmar el límite oficial de GeckoTerminal (los 30 peticiones/min son suposición; medido ≈4,7 válidas/min).

## Decisiones

### D1. Vigilancia (recolector v2)
- Vigilancia **por niveles sin expulsión**: todo pool elegible o candidato tiene prioridad sobre el resto y se muestrea denso hasta que expire el tiempo máximo de mantenimiento. Se quita el tope que bloquea 24 h.
- **Estado persistido** (los pools seguidos sobreviven a un reinicio) y **evitar el sueño del Mac** (`caffeinate`, enchufado y con la tapa abierta).
- **Métrica de cobertura diaria** como condición de aptitud para evaluar: si un día no alcanza el umbral, ese día se excluye o se marca.
- Arreglar tope, niveles y estado **obliga a reiniciar** el recolector; la regla de cierre y la métrica son solo de simulador/replay.

### D2. Plan de operación común (simulador v2)
Un plan por posición, **inmutable, fijado antes de comprar y registrado en cada trade**. La estrategia decide solo la entrada; el plan decide la salida, igual para todas las estrategias y para la línea nula.
- Entrada: se llena en la **siguiente observación**, con tope de desvío de precio.
- Stop −20 % sobre el precio de entrada real. Venta del 50 % al +50 %; el resto con **trailing 25 %** sobre el máximo observado y el stop sube a break-even. Techo +300 %. Tiempo máximo 30 min (2 h si ya se vendió el parcial).
- Realismo: un stop nunca se llena mejor que su nivel; un objetivo no tiene suelo. Requiere venta parcial en `engine.py`.
- Evidencia débil: solo SEC y Solidus Labs vía resúmenes. Los valores 25 %, +50 %, +300 % son puntos de partida.

### D3. Capital sin plazas fijas (simulador v2)
- Contabilidad en **SOL**, convirtiendo cada snapshot con el SOL/USD del mismo instante (SOL ≈ 109,28 USD [V]).
- Se sustituye `max_open_positions` por presupuesto de riesgo: riesgo abierto ≤ 50 % del capital inicial contando el rug como pérdida total, reserva de caja 40 %, tamaño ≤ 1 % de la liquidez del pool.
- **Contradicción del informe de capital resuelta:** proponía 7 % (≈0,07 SOL ≈ 7,6 USD) y a la vez un mínimo viable ≈0,09 SOL (regla `tamaño ≥ 200 × comisión de red`, con red = 0,05 USD → 10 USD). El 7 % incumple su propia regla. Se aplica la regla del mínimo, que es la que protege del coste fijo: **tamaño = 10 % del capital inicial (0,1 SOL ≈ 10,9 USD)**. Con riesgo ≤ 50 % salen **hasta 5 posiciones a la vez**, normalmente 2-4. El número es una consecuencia, no un parámetro; puede ser 0.
- "No perder el SOL" **no es garantizable**. Objetivo medible: caída máxima de equity ≤ 20 % (0,8 SOL) con **parada automática** (no más entradas, se liquida lo vendible). Un rug es un salto y puede saltarse la parada; se declara en el informe. "No gana" es resultado válido.
- La interpretación de "máximo/mínimo de posiciones": **sin tope ni suelo fijos; no se fuerzan entradas**.
- **Red de la cartera de 1 SOL:** solo **Solana**, porque un saldo en SOL no compra tokens de Base. La prueba de ventaja usa **retornos por entrada normalizados** en ambas redes. Solo Solana implica menos entradas para la cartera; el recuento de 500 entradas se evalúa sobre retornos normalizados.

### D4. Posiciones que dejan de verse
- Un solo límite de reloj: **15 minutos sin observar ese pool** (equivale a 3 intervalos de 300 s).
- **Solo desaparece ese pool:** se cuenta como **pérdida total**.
- **Cae todo el recolector** (sueño, fallo; ningún pool observado): último precio conocido menos deslizamiento. Esto evita convertir un problema del portátil en un "resultado de la estrategia". Sensibilidad: pérdida total y exclusión de las entradas afectadas.

### D5. Evaluación (simulador v2)
- Unidad estadística: **retorno neto normalizado por entrada** (rugs y atascadas a −100 %), nunca PnL en dinero.
- **Bootstrap por bloques** (día o 6-12 h), emparejado por pool, con semilla fija. **Hay que escribirlo antes de evaluar.**
- Se reportan por separado: (a) ventaja sin restricción de capital frente a `random_eligible` y `new_pool_momentum`; (b) supervivencia/cartera del 1 SOL, junto a `no_trade` y la nula.
- Un solo valor a priori para objetivo, stop, trailing, tamaño y riesgo; sin barridos sobre el periodo de evaluación.

### D6. Preregistro y calendario
- Se trata como **simulador v2**. El preregistro nuevo es una **enmienda fechada en un commit aparte**; no se edita `agent-loop-preregistration.md` en su sitio. Los pesos y umbrales de `rules` siguen congelados.
- **Nuevo corte = el más tardío entre** el arranque del recolector v2 y el commit del preregistro del simulador v2. Criterios go/no-go sin cambios; las 4 semanas y las 500 entradas se cuentan desde ese corte. Los datos anteriores no se rescatan.
- Reiniciar ahora cuesta poco (lo anterior solo vale como humo); esperar solo hace más tentador rescatarlo.
- Orden: evitar el sueño → este registro → spec (el usuario revisa un resumen en lenguaje llano) → plan → recolector v2 + simulador v2 + bootstrap → un único reinicio → nuevo corte.
- El recolector corre desde `src/` de la carpeta principal: el reinicio se hace desde un commit conocido y no se prueba código a medias en esa misma carpeta con el proceso en marcha.

## Lo que sigue sin saberse
- Si los snapshots traen precio nativo en SOL, y la comisión de red real de un swap pequeño.
- El límite real de GeckoTerminal y la tasa real de rug/MEV (todo el equilibrio depende de ella).
- Si los valores de partida son buenos: no están calibrados.
- Si el Mac duerme por energía o por otra causa; la mitigación se verifica con la métrica de cobertura.

## Lo que el consejo no puede decidir
Aprobar el spec escrito, autorizar `git push`, relajar paper-only/sin claves, ni cambiar los criterios go/no-go.
