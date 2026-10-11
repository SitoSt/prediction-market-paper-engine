# Roadmap del proyecto (actualizado el 11-oct-2026)

Todo es **solo paper**: sin modo live, wallets, claves ni firma de órdenes (`CLAUDE.md`). "No-go / seguir recogiendo datos" es un resultado válido y esperable; ninguna estrategia se da por rentable.

Leyenda: **HECHO** · **PRÓXIMO** · **EN ESPERA** (depende de otra cosa o del usuario) · **PLANIFICAR** (idea aceptada, sin diseño) · **APARCADO** · **FUERA** (prohibido por `CLAUDE.md` o decisión aparte).

## Próximo punto

**Operador paper en directo v2. Estado: plan A (motor) hecho y fusionado; siguiente, plan B** (arranque en `docs/superpowers/plan-b-kickoff.md`). Spec: `docs/superpowers/specs/2026-10-11-live-paper-operator-v2-design.md`, aprobado por el usuario el 11-oct con la Enmienda 2: monedas consolidadas de Solana, 0,2 SOL). Un operador que corre 24/7 en el servidor Ubuntu con una cartera de prueba en SOL, vigila primero sus posiciones abiertas, usa un plan de operación común, reparte el dinero por riesgo y compara varias estrategias a la vez sobre los mismos datos en directo.

Orden: revisión del spec por el usuario → planes A–E (motor v2, feed/vigilancia, operador, evaluación, despliegue) → prueba funcional corta en el Mac → commit del preregistro v2 → arranque en el servidor → **nuevo corte** → 4 semanas y 500 entradas → veredicto.

## Vista general

| # | Línea de trabajo | Estado | Dónde está |
|---|---|---|---|
| 1 | Motor paper de Polymarket (Tasks 1–13) | **HECHO** (pendiente verificar `docker build` y la conexión en vivo; el bloqueo de la DGOJ en España impide arrancar el recolector desde allí; un servidor en casa, en España, seguiría bloqueado) | `docs/HANDOFF.md`, specs/plan del 8-oct |
| 2 | Meme coins V1: recolector, simulador, replay, informes | **HECHO** y fusionado en `main` (695 tests) | `docs/research/memecoin.md` |
| 3 | Criterios go/no-go de meme coins (fijados antes de ver datos) | **HECHO**; el bootstrap que exigen **no está escrito** | `docs/research/memecoin-go-no-go.md` |
| 4 | Capa de agentes, plan 1: proveedor `rules` + `agent_gated_rules` | **HECHO** y fusionado; su preregistro (corte 11-oct 11:12:46Z) queda **superado por el nuevo corte de v2** | `docs/research/agent-loop-preregistration.md` |
| 5 | Diagnóstico de por qué hay pocas entradas | **HECHO** | `docs/research/entries-diagnosis-2026-10-11.md` |
| 6 | Consejo del 11-oct (plan de operación, capital, vigilancia, evaluación) y su enmienda | **HECHO** | `docs/research/council/2026-10-11-decision-record.md` |
| 7 | **Operador en directo v2** | **PRÓXIMO** (spec escrito) | spec del 11-oct |
| 8 | Servidor Ubuntu 24/7 (despliegue del operador) | **EN ESPERA** de 7; decidir cómo llega el código | spec §12 |
| 9 | Interfaz web para ver todo en tiempo real de forma interactiva | **PLANIFICAR** (el usuario escribirá su spec; solo lectura del estado) | spec §5 |
| 10 | Capa de agentes, plan 2: Claude como proveedor (Claude Code `-p`, luego API), bucle en vivo, presupuesto de llamadas | **EN ESPERA** de 7 | `2026-10-11-agent-loop-paper-design.md` |
| 11 | Rastreador de carteras (piezas 1–3: rastreador, descubrimiento/puntuación, copia paper) | **EN ESPERA** del usuario (cuenta Helius gratuita y ≥30 carteras con las descartadas) | `docs/research/council/2026-10-10-decision-record.md`, `wallet-candidates-2026-10-10.md` |
| 12 | Universo de pools consolidados (medianos/grandes), 0,2 SOL | **DECIDIDO el 11-oct (Enmienda 2)**: es el universo del operador v2 | spec §9, decision record Enmienda 2 |
| 13 | Jev (TypeSafe) como proveedor de juicios | **APARCADO** (requiere créditos de pago) | spec de agentes §4 |
| 14 | Sentimiento y redes sociales | **APARCADO**: experimento aparte tras 10 | spec de agentes §6 |
| 15 | Ejecución con dinero real | **FUERA** por `CLAUDE.md`; decisión aparte del usuario, solo con evidencia previa | — |

## Dependencias

```
2,3,4,5,6 (hecho) --> 7 operador v2 --> 8 servidor 24/7 --> evaluación 4 semanas
                         |                   |
                         +--> 9 interfaz web (lee el estado de 7)
                         +--> 10 agentes con Claude (plan 2)
                                  +--> 14 sentimiento (experimento aparte)
11 rastreador de carteras  (independiente; espera al usuario)
12 universo consolidado    (independiente; decisión del usuario)
13 Jev                     (opcional, después de 10)
15 dinero real             (solo tras evidencia y decisión explícita)
```

## Detalle del próximo punto: planes del operador v2

| Plan | Contenido | Depende de |
|---|---|---|
| A | **HECHO** (motor v2: plan inmutable, tamaño por riesgo, ventas parciales, trailing, SOL, parada del 20 %; falta cablearlo en replay/operador, plan C) | — |
| A2 | Estrategias para consolidadas (ruptura 24 h, reversión tras caída) y regla de universo | A, B |
| B | Feed y vigilancia: niveles, presupuesto de peticiones, estado persistido, cobertura, fuente secundaria | — |
| C | Operador: bucle, cartera por estrategia, registro de ventaja, persistencia v8, comando `memecoin operate`, latido | A, B |
| D | Evaluación: bootstrap por bloques, informe v2, enmienda de preregistro | A (puede ir en paralelo) |
| E | Despliegue en Ubuntu: Docker o systemd, copias, avisos | C |

## Decisiones pendientes del usuario

1. ~~Revisar el spec del operador v2~~ **Aprobado el 11-oct.** Plan A **fusionado en `main` el 11-oct**. Pendiente: poner la clave gratuita de Jupiter en `.env` (plan B).
2. ~~Universo y capital~~ **Decidido el 11-oct:** consolidadas y 0,2 SOL. Falta: ¿solo etiqueta meme o todas las que pasen la regla? y clave gratuita de Jupiter.
3. Cómo llega el código al servidor (un `git push` requiere confirmación expresa).
4. Spec de la interfaz web (la hará el usuario).
5. Cuenta Helius gratuita y lista de carteras (para la línea 11).
6. Región del servidor si algún día se quiere Polymarket (línea 1).

## Pendientes técnicos conocidos

- **Motor v2 (plan A), pendientes que heredan otros planes** (revisión final del 11-oct): (1) el enfriamiento de 24 h es por pool, no por token: el plan B debe fijar un pool por token durante toda la ejecución o añadir una clave de token (obligatorio antes de evaluar); (2) `price_usd` de las filas de venta en v2 es neto de comisión y con tope, distinto del de V1 y del de las compras: documentarlo o alinearlo antes del informe v2 (plan D) y no reconstruir el bruto como `usd_amount + fee_usd`; (3) las ventas pendientes no caducan y la liquidación espera al siguiente snapshot de cada pool: lo cubre el operador (plan C); (4) el depósito de cuenta de una moneda "rugada" sigue contando en el equity (0,00149 SOL): declararlo en el informe o darlo por perdido; (5) mover `state.observe()` antes del salto por `exit_pending` en `_observe_positions` (solo importa si la latencia supera el intervalo de muestreo); (6) tests: `_reserved == 0` tras rechazos, límites exactos, parada con latencia > 0.
- Escribir el bootstrap que exige el go/no-go.
- Que `compare` y `report` muestren los umbrales `max_rug_risk` y `min_enter_probability` usados, y registrar los fallos del proveedor (antes de la evaluación).
- Verificar el límite real de GeckoTerminal y de DexScreener.
- Verificar `docker build` y la conexión en vivo (Polymarket).
- Menores diferidos en `docs/superpowers/reviews/` y en el ledger de la ejecución del plan 1 (`.superpowers/sdd/`).
