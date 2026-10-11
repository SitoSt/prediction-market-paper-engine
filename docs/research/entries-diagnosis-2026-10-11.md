# Diagnóstico: por qué el simulador abre tan pocas entradas (11-oct-2026)

Solo datos anteriores a la fecha de corte del preregistro (2026-10-11T11:12:46Z), sobre una copia de `data/memecoin.db`. Solo se cuentan motivos de rechazo; no se miró ningún PnL. No es evidencia de rentabilidad.

## Qué se midió
- Periodo: 9-oct 18:20 UTC a 11-oct 11:12 UTC. Unos 14 500 pools vistos; 1 473 llegaron a ser elegibles (liquidez y edad); 415 tuvieron además señal de momentum; 306 de ellos pasan el filtro de riesgo de `rules`.
- Con los ajustes por defecto (bankroll 100, orden 10, máximo 3 posiciones abiertas), `new_pool_momentum` y `agent_gated_rules` abren 8 posiciones cada una. Más de mil intentos de compra se rechazan por `max_open_positions` (1 008 y 706 respectivamente).

## Causa observada
- Las 8 compras ocurren todas en las primeras horas. Desde el 9-oct ~21:40 UTC no entra ninguna.
- Tres posiciones (p59, p60, p62) quedaron abiertas para siempre porque el recolector **dejó de muestrear esos pools** poco después de la compra (últimas muestras 21:14 y 21:39 UTC). El motor solo ejecuta una venta con una observación posterior del mismo pool, así que la venta nunca se ejecuta y las posiciones ocupan las 3 plazas durante todo el resto del periodo (~38 h).
- No eran rugs: la liquidez de esos pools subía o se mantenía. Dejaron de muestrearse por otra razón.

## Lo que no se sabe
- Por qué el recolector dejó de seguir esos pools. El log no muestra reinicios y está lleno de avisos de límite de peticiones (429). Hipótesis sin verificar: el límite de peticiones y el tope de pools seguidos (`max_tracked_pools = 300`) dejan sin muestreo a pools recién descubiertos.

## Consecuencias
- Con esta mecánica, **ninguna estrategia llegaría a 500 entradas** en 4 semanas, y el resultado dependería de unas pocas posiciones bloqueadas. Es un defecto del simulador/recolección, igual para todas las estrategias, no de `agent_gated_rules`.
- No se ha cambiado nada todavía. Cualquier arreglo (regla de cierre conservador para posiciones en pools sin muestreo, y/o mejorar el muestreo, y/o más plazas) debe decidirse y fecharse antes de evaluar, y se aplicaría igual a todas las estrategias.
