# Plan B (feed y vigilancia): punto de partida, 11-oct-2026

Para la sesión que escriba y ejecute el plan B. Lee antes `CLAUDE.md`, `docs/HANDOFF.md` y `docs/ROADMAP.md`. Solo paper (nada de wallets, claves de firma ni órdenes). Una sola carpeta de desarrollo, sin worktrees extra salvo que lo pida el usuario. Explica en español sencillo y con pocos números. Nada de `git push` sin confirmación expresa. Las decisiones de método de mercado van a un consejo de agentes + advisor; el usuario revisa un resumen llano de cada spec.

## Estado de partida
- `main` contiene el motor v2 (plan A): `memecoin/plan.py`, `memecoin/engine_v2.py`, ajustes v2 en `MemecoinSettings` (735 tests). Revisión y decisiones: `docs/superpowers/reviews/2026-10-11-plan-a-engine-review.md`.
- El recolector V1 (pools nuevos) está **parado** y no debe relanzarse en el Mac. Los datos viejos (`data/memecoin.db`, 235 MB) son prueba de humo.
- El usuario tiene una clave gratuita de Jupiter y la pondrá en `.env` (ignorado por git; nunca pegarla en el chat). Añadir entonces a `.env.example` y a la config un `SecretStr` (p. ej. `JUPITER_API_KEY`).

## Qué es el plan B
Feed y vigilancia para el operador v2 con el **universo consolidado** (decidido el 11-oct): spec `docs/superpowers/specs/2026-10-11-live-paper-operator-v2-design.md` §4.1 y §9 y Enmienda 2 en `docs/research/council/2026-10-11-decision-record.md`. Informe de datos del consejo: `docs/research/council/2026-10-11-consolidated-universe.md`.
- Descubrimiento: Token API de Jupiter (`https://api.jup.ag/tokens/v2/tag?query=verified`; sin clave 0,5 peticiones/s, con clave gratuita 1/s). Cada 6 h se baja la lista, se aplica la **regla fija** (antigüedad ≥ 14 días, liquidez ≥ 50 k$, volumen 24 h ≥ 100 k$, sin stables/LST/acciones tokenizadas, mint y freeze desactivados, mínimo de titulares) y se guarda la foto completa (quién pasó y por qué, también los que luego desaparecen). **Todos los tokens de Solana que pasen la regla, sean o no memes** (decisión del usuario). Un pool por token: el más líquido en la foto.
- Vigilancia: reservas y precio por GeckoTerminal cada 5 min (`tokens/multi` y `pools/multi`, hasta 30 por llamada; **sin verificar** que `pools/multi` acepte 30 en la API pública), vigilando primero las posiciones abiertas; estado persistido; métrica de cobertura diaria; fuente secundaria (DexScreener) para verificar monedas no vistas (límite sin verificar).
- Procedimiento de posiciones no vistas: spec §8 / E2.
- La tabla de presupuesto de peticiones del spec §4.1 fue pensada para pools nuevos y queda superada por §9.

## Obligatorio dentro del plan B (heredado del plan A)
1. **Una clave de token** o un pool fijo por token durante toda la ejecución: el enfriamiento de reentrada del motor v2 es por pool (R6). Hay que resolverlo antes de evaluar. `PoolSnapshot` no tiene token.
2. **De dónde sale el SOL/USD** que el motor recibe como `sol_usd(snapshot) -> Decimal` (puede ser un snapshot del pool SOL/USDC o el precio de Jupiter).
3. Medir el límite real de GeckoTerminal en el servidor antes del corte y fijar de antemano qué se recorta si no cabe (spec §4.1).
4. Verificar términos de uso de GeckoTerminal/Jupiter para conservar datos.
5. Las fotos del universo deben empezar cuanto antes: Jupiter no da listas históricas.

## Abierto o por decidir (no bloquea escribir el plan)
- Cómo llega el código al servidor Ubuntu (un `git push` necesita la confirmación del usuario).
- Si Claude Code en modo no interactivo se autentica sin pantalla, o se usa clave de API (plan 2 de agentes).
- Preregistro nuevo para este universo (fichero aparte, commit fechado antes del corte; `memecoin-go-no-go.md` no se toca): propuesta del escéptico en `docs/research/council/2026-10-11-consolidated-quant-skeptic.md`.

## Resto de planes (ver `docs/ROADMAP.md`)
A2 estrategias (ruptura 24 h, reversión tras caída, nula `random_eligible`, `no_trade`), C operador (cartera por estrategia, registro de ventaja, persistencia v8, comando `memecoin operate`, vigilancia de posiciones no vistas), D evaluación (bootstrap por bloques, informe v2), E despliegue en Ubuntu. Pendientes técnicos y avisos menores del plan A: `docs/ROADMAP.md`.

## Cómo empezar
Con el spec aprobado no hace falta un nuevo brainstorming general: usa la skill `superpowers:writing-plans` para el plan B (acotado a feed y vigilancia), consulta al advisor antes de fijar el diseño, y ejecuta con subagentes y revisión por tarea como en el plan A.
