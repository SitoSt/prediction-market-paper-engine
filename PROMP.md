# Proyecto: Prediction Market Arbitrage Engine

Quiero continuar un proyecto de investigación y desarrollo de un bot de trading algorítmico para prediction markets. El objetivo inicial NO es ganar dinero rápidamente, sino determinar mediante datos reales si existe una estrategia con edge estadístico y ejecutable con un capital inicial pequeño (~30–50 €).

Quiero que actúes como **quant researcher + software architect + trading systems engineer**, con mentalidad extremadamente crítica. No quiero que des por válida ninguna estrategia porque aparezca en Twitter, GitHub o porque matemáticamente parezca "risk-free". Quiero demostrarla con datos, costes, liquidez y ejecución realista.

---

# 1. Contexto original

Estoy interesado en los sistemas de trading con bots que he visto en X/Twitter.

Uno de los posts describe un sistema que combina:

- Claude Opus como investigador de estrategias.
- Minara AI como sistema que proporciona datos de mercado y backtesting con comisiones.
- Pruebas de riesgo y stress testing.
- Paper trading antes de operar.
- Autopilot 24/7 únicamente después de aprobar una estrategia.
- Revisión nocturna de las estrategias/resultados.

La idea importante que quiero conservar es:

> Una IA puede investigar y proponer estrategias, mientras que un sistema determinista separado se encarga de datos, backtesting, riesgo y ejecución.

Otro post describe un bot de Solana que supuestamente convirtió aproximadamente $52 en $4.392 en 24 horas mediante unas 190 operaciones.

El sistema:

- estudió más de 10k tokens históricos de Solana;
- aprendió patrones de monedas muertas/rugs;
- monitorizaba nuevos lanzamientos;
- filtraba tokens con liquidez insuficiente;
- filtraba LP locks demasiado cortos;
- filtraba deployers con demasiado supply;
- compraba únicamente tokens que pasaban todos los filtros;
- hacía muchas operaciones pequeñas;
- tuvo aproximadamente 157 operaciones verdes y 33 rojas;
- los pequeños beneficios acumulados fueron más importantes que los grandes x2.9–x9.

NO debemos asumir que este resultado es reproducible. Debemos tratarlo como una hipótesis.

---

# 2. Decisión provisional sobre el mercado

Inicialmente consideramos Solana/memecoins porque tiene muchas oportunidades y mucha información on-chain.

Sin embargo, decidimos investigar primero **prediction markets**, porque permiten formular estrategias matemáticamente más limpias y, potencialmente, empezar con solo 30–50 €.

La estrategia inicial candidata es:

## Complete-set / YES-NO arbitrage

Si:

YES ask + NO ask < 1

podría existir una oportunidad porque uno de los dos lados acabará pagando $1.

Ejemplo:

YES = $0.48
NO = $0.49

Coste = $0.97

Payout = $1.00

Gross edge = $0.03

Pero esto NO debe considerarse beneficio garantizado hasta tener en cuenta:

- fees;
- spread;
- slippage;
- profundidad del order book;
- tamaño realmente ejecutable;
- partial fills;
- latencia;
- cambios del precio entre las dos órdenes;
- resolución del mercado;
- riesgo de reglas de resolución;
- riesgo de contraparte/plataforma;
- errores de API;
- fallos de ejecución;
- capital bloqueado;
- tiempo hasta settlement.

La fórmula conceptual correcta debe ser algo parecido a:

NET EDGE =
gross edge
- trading fees
- slippage
- execution costs
- expected failed/partial-fill cost
- other relevant costs

---

# 3. Descubrimiento crítico realizado

Ya hemos encontrado varios proyectos open source que debemos estudiar ANTES de desarrollar nuestro sistema.

## Repo 1 — oraclebook

GitHub:

https://github.com/jabrahamtech/oraclebook

Es probablemente el repositorio más importante para estudiar.

El autor explica que construyó un bot de Polymarket, lo ejecutó en vivo y descubrió que algunos "obvious edges", incluyendo complete-set arbitrage, NO sobrevivían a la dinámica real de fills.

Esto es extremadamente importante.

La infraestructura se centra en:

- live order-book feeds;
- strategies;
- composable risk gates;
- paper executor;
- live executor;
- recording;
- replay;
- backtesting con order flow real;
- arquitectura event-driven;
- venue abstraction.

Conceptualmente:

Feed
→ Strategy
→ Risk Gates
→ Executor
→ Replay

El objetivo es poder grabar order books reales y posteriormente reproducirlos para evaluar una estrategia.

MIT licensed.

ESTUDIAR ESPECIALMENTE:

- arquitectura;
- feed;
- order book representation;
- strategy interface;
- executor;
- paper fills;
- replay;
- risk gates;
- cómo representa eventos;
- cómo calcula PnL;
- cómo explica el fallo del complete-set arbitrage;
- limitaciones conocidas;
- tests.

---

# Repo 2 — poly-arbitrage-bot

GitHub:

https://github.com/zostaff/poly-arbitrage-bot

Este repo implementa dos tipos de arbitrage:

1. Cross-exchange entre Polymarket y Kalshi.
2. Arbitrage interno de Polymarket en mercados multi-outcome.

Tiene arquitectura:

src/
    clients/
    matching/
    analysis/
    execution/
    risk/
    storage/
    config/
    utils/
tests/

Características relevantes:

- Polymarket client;
- Kalshi client;
- market matching;
- edge calculation;
- slippage estimation;
- parallel execution;
- partial-fill recovery;
- quarter-Kelly;
- circuit breaker;
- position limits;
- SQLite telemetry;
- paper mode;
- live mode;
- tests.

Parámetros mencionados en README:

MIN_EDGE_BPS = 50
MAX_POSITION_USD = 500
QUARTER_KELLY = true
DRAWDOWN_LIMIT = 0.15
MATCH_AUTO_THRESHOLD = 0.85
MATCH_REVIEW_THRESHOLD = 0.65
OPPORTUNITY_TTL_MS = 1500

ESTUDIAR ESPECIALMENTE:

- market matching;
- edge calculation;
- fee calculation;
- slippage;
- cross-market arbitrage;
- partial-fill recovery;
- risk;
- TTL;
- tests;
- paper mode;
- live safeguards.

---

# Repo 3 — karb

GitHub:

https://github.com/kmizzi/karb

Es un bot específico de Polymarket centrado en complete-set arbitrage.

Características:

- WebSocket real-time monitoring;
- múltiples conexiones;
- hasta ~1500 markets;
- async order execution;
- HTTP/2;
- parallel order signing;
- order monitoring;
- automatic cancellation;
- liquidity filtering;
- resolution-date filtering;
- dashboard;
- notifications;
- dry-run/live modes.

Configuración relevante:

MIN_PROFIT_THRESHOLD = 0.005
MAX_POSITION_SIZE = 100
MIN_LIQUIDITY_USD = 10000
MAX_DAYS_UNTIL_RESOLUTION = 7
DRY_RUN = true

ESTUDIAR ESPECIALMENTE:

- market discovery;
- WebSocket implementation;
- opportunity detection;
- liquidity filtering;
- order execution;
- cancellation;
- latency;
- handling de órdenes;
- cómo implementa el complete-set arbitrage.

---

# Repo 4 — OctoBot Prediction Market

GitHub:

https://github.com/Drakkar-Software/OctoBot-prediction-market

Tiene:

- Polymarket integration;
- paper trading;
- UI;
- self custody;
- estrategia de arbitrage en desarrollo;
- arquitectura general de trading bot.

No debe ser nuestro core, pero puede servir para estudiar:

- UI;
- configuración;
- paper trading;
- integración;
- gestión de usuarios/keys.

---

# Repo 5 — AI arbitrage bot

GitHub:

https://github.com/pgarenani-alt/arbitrage-bot

Incluye ideas de:

- Polymarket;
- Kalshi;
- market matching;
- embeddings;
- XGBoost;
- Claude.

No usarlo como base inicialmente.

Solo estudiar cómo incorpora IA y si alguna idea puede ser útil posteriormente.

---

# Repo adicional

También se encontró un proyecto denominado:

Double Time HFT / Kalshi-Polymarket arbitrage bot

GitHub:

https://github.com/RichardFeynmanEnthusiast/kalshi-polymarket-arbitrage-bot

Utiliza ideas de:

- DDD;
- event-driven architecture;
- hexagonal architecture;
- order book;
- market state;
- arbitrage opportunities;
- domain/services.

Estudiarlo principalmente por arquitectura.

---

# 4. IMPORTANTE: no quiero simplemente copiar un repo

La estrategia de trabajo debe ser:

repos existentes
→ estudiar
→ entender
→ identificar qué funciona
→ identificar qué NO funciona
→ comparar arquitecturas
→ diseñar nuestro sistema
→ implementar
→ validar

No quiero hacer un fork y cambiar variables.

Quiero construir un sistema propio basándonos en las mejores ideas.

---

# 5. Objetivo principal

Crear una plataforma propia llamada provisionalmente:

## Prediction Arbitrage Engine

La primera versión NO debe ser un bot live.

Debe ser una plataforma de investigación capaz de:

1. descubrir mercados;
2. recibir order books;
3. detectar oportunidades;
4. calcular edge bruto;
5. calcular fees;
6. calcular slippage;
7. calcular tamaño ejecutable;
8. calcular NET EDGE;
9. registrar oportunidades;
10. simular ejecuciones;
11. grabar order flow;
12. reproducir order flow;
13. backtestear estrategias;
14. hacer paper trading;
15. medir resultados;
16. solo posteriormente permitir live execution.

---

# 6. Arquitectura conceptual

Quiero estudiar y eventualmente implementar una arquitectura similar a:

                         PLATFORM
                            |
              +-------------+-------------+
              |                           |
          MARKET DATA                MARKET METADATA
              |                           |
              +-------------+-------------+
                            |
                     ORDER BOOK ENGINE
                            |
                     OPPORTUNITY ENGINE
                            |
              +-------------+-------------+
              |             |             |
          ARBITRAGE     CROSS-VENUE     OTHER
          STRATEGY       STRATEGY     STRATEGIES
              |             |             |
              +-------------+-------------+
                            |
                       COST MODEL
                            |
                       RISK ENGINE
                            |
                    PAPER EXECUTOR
                            |
                    RECORD / REPLAY
                            |
                       STATISTICS
                            |
                     LIVE EXECUTOR
                       (future)

---

# 7. Separación entre IA y trading

Esta separación es fundamental.

## IA

La IA podrá:

- investigar estrategias;
- analizar datos;
- proponer hipótesis;
- detectar anomalías;
- estudiar nuevos mercados;
- generar ideas;
- analizar resultados;
- proponer modificaciones;
- hacer research;
- ayudar a programar nuevas estrategias.

## Código determinista

Debe controlar:

- órdenes;
- posición;
- tamaño;
- límites;
- fees;
- slippage;
- stop conditions;
- circuit breaker;
- drawdown;
- exposición;
- capital;
- ejecución;
- kill switch.

NUNCA quiero que un LLM tenga libertad directa para decir:

"Compra $17.43 de este mercado."

El flujo futuro ideal sería:

AI
→ Hypothesis
→ Formal Strategy
→ Backtest
→ Stress Test
→ Paper
→ Human/Rule Approval
→ Live

---

# 8. Primera estrategia

Empezar únicamente con:

## Complete-set arbitrage

Primera detección:

YES ASK + NO ASK < 1

Pero mejorarla inmediatamente:

YES ASK + NO ASK
+ fees
+ expected slippage
+ execution risk
< payout

Además debe comprobar:

- cantidad disponible en ambos order books;
- profundidad;
- market status;
- resolución;
- reglas;
- tiempo hasta resolución;
- capacidad real de ejecutar ambas patas.

---

# 9. Segunda estrategia

Después investigar:

## Cross-exchange arbitrage

Polymarket ↔ Kalshi

Ejemplo:

Polymarket YES = 0.62
Kalshi YES = 0.59

o combinaciones equivalentes entre YES/NO.

Pero existe un problema fundamental:

### Market matching

Dos mercados que parecen iguales pueden tener:

- diferentes fechas;
- diferentes fuentes de resolución;
- diferentes thresholds;
- diferentes wording;
- diferentes reglas;
- diferentes condiciones de settlement.

Por tanto, el matching debe ser extremadamente conservador.

Nunca hacer auto-trade únicamente porque los nombres sean similares.

---

# 10. Tercera fase futura

Investigar:

- cross-market arbitrage;
- logical arbitrage;
- mutually exclusive outcomes;
- complementary outcomes;
- temporal relationships;
- correlated markets;
- probability mispricing.

Pero NO implementar hasta que las primeras estrategias estén correctamente instrumentadas.

---

# 11. Prediction market providers

Investigar como mínimo:

### Polymarket

Documentación oficial:
https://docs.polymarket.com/

Estudiar:

- CLOB;
- WebSockets;
- market data;
- order books;
- fees;
- order placement;
- settlement;
- API limits;
- geographic restrictions;
- minimum order sizes;
- maker/taker behaviour.

### Kalshi

Documentación oficial:
https://docs.kalshi.com/

Estudiar:

- market data;
- order books;
- WebSockets;
- fees;
- authentication;
- order placement;
- settlement;
- geographic/legal limitations.

### Jupiter Prediction Markets

Documentación oficial:
https://dev.jup.ag/

Investigar:

- Prediction Markets API;
- market discovery;
- order books;
- aggregated liquidity;
- Polymarket/Kalshi integration;
- order execution;
- fees;
- minimum order;
- settlement.

Jupiter puede ser especialmente interesante como capa de acceso/agregación.

---

# 12. Capital inicial

Capital teórico inicial:

## 30–50 €

NO quiero utilizar todo el capital desde el principio.

Propuesta:

- 30–50 € bankroll;
- primeros experimentos = 0 €;
- paper trading;
- posteriormente live con ~5 €;
- después 10 €;
- aumentar solo si los datos justifican el aumento.

El objetivo inicial NO es convertir 50 € en 500 €.

El objetivo es demostrar:

> Existe un edge estadísticamente significativo después de costes y ejecución realista.

---

# 13. Métricas obligatorias

Para cada oportunidad guardar:

- timestamp;
- market;
- venue;
- strategy;
- YES bid;
- YES ask;
- NO bid;
- NO ask;
- spread;
- depth;
- executable size;
- gross edge;
- estimated fees;
- estimated slippage;
- estimated net edge;
- latency;
- opportunity lifetime;
- execution result;
- partial fill;
- final PnL.

Y a nivel agregado:

- total opportunities;
- executable opportunities;
- average edge;
- median edge;
- net edge;
- fill rate;
- partial-fill rate;
- failed execution rate;
- expected value;
- realized PnL;
- Sharpe;
- max drawdown;
- capital utilization;
- average holding time;
- opportunity frequency.

---

# 14. Lo más importante: ejecutar el estudio antes de construir

Quiero que antes de escribir código respondas:

### A.
¿Qué repos existentes deberíamos reutilizar o estudiar?

### B.
¿Qué partes de cada repo son realmente buenas?

### C.
¿Qué partes son peligrosas o están incompletas?

### D.
¿Qué aprendemos de oraclebook sobre el fracaso del complete-set arbitrage?

### E.
¿Existe evidencia de que el arbitrage sea realmente rentable después de fills?

### F.
¿Con 30–50 € tiene sentido?

### G.
¿Qué fees tenemos?

### H.
¿Qué mínimo de orden existe?

### I.
¿Qué liquidez típica podemos encontrar?

### J.
¿Cuál debería ser nuestro minimum net edge?

### K.
¿Cuánto capital necesitamos por oportunidad?

### L.
¿Cuánto tiempo puede permanecer abierta una oportunidad?

### M.
¿Es viable operar desde España?

### N.
¿Qué problemas regulatorios/fiscales debemos investigar antes de live?

---

# 15. Research sobre GitHub

No te limites a los README.

Para cada repo importante:

1. inspecciona el árbol;
2. encuentra el entry point;
3. encuentra la implementación del feed;
4. encuentra order book;
5. encuentra opportunity detection;
6. encuentra fee model;
7. encuentra slippage model;
8. encuentra execution;
9. encuentra risk;
10. encuentra paper trading;
11. encuentra tests;
12. revisa issues relevantes;
13. revisa commits recientes si ayudan a determinar estado;
14. identifica código abandonado;
15. identifica TODOs;
16. identifica bugs potenciales;
17. identifica decisiones arquitectónicas.

Especialmente para `oraclebook`, quiero entender exactamente qué significa:

> "complete-set arbitrage doesn't survive real fill dynamics"

No quiero repetir esa estrategia sin entender el motivo.

---

# 16. Diseño técnico deseado

No quiero microservicios prematuramente.

Primera versión:

Python.

Preferencias:

- Python 3.12+
- asyncio
- httpx
- WebSockets
- Pydantic
- SQLite inicialmente
- PostgreSQL/TimescaleDB si posteriormente necesitamos más datos
- pytest
- Docker opcional

Arquitectura modular:

src/
    domain/
    feeds/
    venues/
    strategies/
    analysis/
    execution/
    risk/
    replay/
    storage/
    config/
    cli/

tests/

data/

scripts/

---

# 17. Principio fundamental de diseño

Quiero que una estrategia sea intercambiable.

Algo conceptualmente parecido a:

Strategy
→ receives MarketEvent
→ returns zero or more OrderIntent

El resto del sistema permanece igual.

Así podemos pasar de:

CompleteSetArbitrage

a:

CrossVenueArbitrage

sin reescribir:

- feeds;
- execution;
- storage;
- risk;
- replay.

---

# 18. Paper trading

El paper executor NO debe asumir fills perfectos.

Debe modelar:

- order book;
- available liquidity;
- price;
- slippage;
- latency;
- partial fills;
- cancellation;
- stale orders.

Si una estrategia solo funciona con:

"compro instantáneamente al precio que vi"

debe considerarse inválida.

---

# 19. Replay

El sistema debería poder:

```bash
record
```

para guardar order-book events reales.

Y:

```bash
replay
```

para reproducirlos a velocidad normal o acelerada.

Ejemplo conceptual:

```bash
prediction-engine record --venue polymarket
prediction-engine replay --strategy complete_set
```

El resultado debe producir:

- trades simulados;
- PnL;
- fills;
- markouts;
- drawdown;
- edge capture.

---

# 20. Risk engine

Desde el primer día.

Debe soportar:

- max position;
- max total exposure;
- max daily loss;
- max drawdown;
- max market exposure;
- stale opportunity timeout;
- minimum net edge;
- minimum liquidity;
- maximum slippage;
- maximum latency;
- circuit breaker;
- kill switch.

Nunca permitir live execution si alguno de los límites falla.

---

# 21. Seguridad

Nunca guardar private keys directamente en Git.

Usar:

- `.env` solo local;
- `.env.example`;
- secrets manager posteriormente;
- separación entre read-only API y trading API;
- dry-run por defecto.

El sistema debe arrancar en paper mode.

Live debe requerir múltiples condiciones explícitas.

---

# 22. Lo que NO quiero

No quiero:

- promesas de rentabilidad;
- copiar estrategias de Twitter sin validarlas;
- backtests con datos inventados;
- ignorar fees;
- ignorar slippage;
- asumir fills perfectos;
- usar OHLCV para estrategias de microestructura;
- meter IA porque "queda guapo";
- construir 20 microservicios;
- usar leverage inicialmente;
- hacer trading live antes del paper validation.

---

# 23. Solana como plan B

Si después de investigar prediction-market arbitrage descubrimos que:

- las oportunidades son demasiado escasas;
- los edges son demasiado pequeños;
- fees destruyen el edge;
- la liquidez es insuficiente;
- execution risk elimina el beneficio;

entonces pivotaremos hacia:

## Solana Launch Hunter

Arquitectura futura:

New Token
→ Liquidity
→ LP
→ Mint Authority
→ Holder Distribution
→ Creator Wallet History
→ Trading Activity
→ Social Momentum
→ Rug Probability
→ Opportunity Score
→ Paper Trading
→ Live

La idea será estudiar miles de tokens históricos y construir un dataset de:

- winners;
- losers;
- rugs;
- dead tokens;
- short-lived pumps;
- sustained movers.

Después crear un classifier/risk model.

No empezar por un LLM.

---

# 24. IA futura

Cuando tengamos infraestructura y datos:

AI Research Agent
→ propone hipótesis

Quant Agent
→ formaliza estrategia

Backtest Engine
→ valida

Risk Agent
→ stress tests

Paper Engine
→ valida ejecución

Reviewer
→ analiza resultados

Human/Rules
→ approval

Live Executor
→ ejecuta

Nightly Review
→ analiza rendimiento

La IA NO debe tener acceso directo e ilimitado al dinero.

---

# 25. Resultado esperado de esta sesión

Quiero que esta sesión termine con:

## 1. Market viability report

Comparación:

- Polymarket
- Kalshi
- Jupiter
- prediction-market arbitrage
- Solana como alternativa

## 2. Open-source landscape

Tabla comparando:

- oraclebook
- poly-arbitrage-bot
- karb
- OctoBot
- Double Time HFT
- AI arbitrage bot
- cualquier otro repo relevante que encuentres

Para cada uno:

- lenguaje;
- licencia;
- estado;
- arquitectura;
- estrategia;
- realtime;
- paper trading;
- replay;
- backtesting;
- live;
- risk;
- execution;
- cross-market;
- cross-exchange;
- puntos fuertes;
- problemas.

## 3. Architecture proposal

Diseñar nuestra arquitectura propia.

## 4. Strategy specification

Formalizar matemáticamente Complete-Set Arbitrage.

## 5. Execution model

Explicar exactamente cómo modelaremos:

- fills;
- partial fills;
- latency;
- slippage;
- fees.

## 6. Data model

Diseñar las entidades:

Market
Event
OrderBook
OrderBookSnapshot
Opportunity
OrderIntent
Fill
Position
Trade
Fee
StrategyRun

## 7. MVP roadmap

Por ejemplo:

M0 — Research
M1 — Market discovery
M2 — Order-book collector
M3 — Arbitrage detector
M4 — Cost model
M5 — Recorder
M6 — Replay
M7 — Paper executor
M8 — Risk engine
M9 — Paper validation
M10 — Live $5
M11 — Evaluation
M12 — Scale / pivot

## 8. Go / No-Go criteria

Definir objetivamente cuándo:

- continuar;
- cambiar estrategia;
- abandonar prediction markets;
- pasar a Solana;
- aumentar capital.

---

# 26. Regla final

Quiero que seas crítico conmigo.

Si después de investigar descubres:

> "Esta estrategia probablemente NO funciona con 30–50 €."

dímelo claramente.

No intentes justificar el proyecto porque yo quiera construirlo.

El objetivo es encontrar **un edge real**, no construir un bot bonito.

Y si descubrimos que el arbitrage de prediction markets es demasiado competitivo, quiero que lo digamos y pasemos a otra estrategia.

---

## Primer paso de esta sesión

NO programes todavía.

Primero:

1. Investiga los repos anteriores.
2. Busca otros proyectos open source relevantes.
3. Lee código, tests, issues y documentación.
4. Analiza especialmente `oraclebook`.
5. Investiga APIs y condiciones actuales de Polymarket, Kalshi y Jupiter.
6. Determina si el complete-set arbitrage es realmente viable.
7. Presenta tus conclusiones.
8. Solo después diseñaremos el MVP.
