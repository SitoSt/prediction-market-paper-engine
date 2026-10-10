# Practicante de mercado: copy trading de carteras en Solana (2026-10-10)

Aviso: hice 3 búsquedas rápidas, no una revisión profunda. Lo marcado HECHO tiene URL; lo demás es OPINIÓN de práctica.

## 1. Cómo funciona (hechos)
- Detectar la operación de una cartera: el estándar de producción es Yellowstone gRPC (Geyser), 10-40 ms frente a 300+ ms con polling; el WebSocket se retrasa con carga. Envío con Jito bundle + TPU directo. https://rpcfast.com/blog/how-to-build-a-solana-copy-trading-bot (blog de un proveedor de nodos: interesado).
- Trojan anuncia su motor BOLT con operaciones en menos de 2 s: https://www.quicknode.com/builders-guide/tools/trojan-bot-by-trojan-team
- GMGN, Axiom, BullX, Photon, BonkBot ofrecen seguimiento/copia con filtros antiestafa (misma fuente RPCFast). Latencia real de cada uno: no verificada.
- Guía de copy trading de pump.fun: https://www.quicknode.com/guides/solana-development/defi/pump-fun-copy-trade
- Nota: "10-40 ms" es detectar; copiar (firmar, enviar, entrar en bloque) suma al menos 1-2 bloques (~0,4 s cada uno).

## 2. Riesgos (opinión de práctica, salvo lo indicado)
- Fuentes consultadas dicen que el riesgo de front-running/sandwich es alto y que la señal en pump.fun decae en minutos (resumen de búsqueda, sin estudio empírico; no encontré ninguno que mida cuánto del beneficio es reproducible).
- Opinión: el seguidor casi siempre entra peor. Los bots que copian a la misma cartera compiten entre sí, y el precio ya se movió. Las carteras "famosas" son las más copiadas, así que el desfase se come la ventaja.
- "Exit liquidity": una cartera pública puede comprar barato, esperar a que sus seguidores compren y vender sobre ellos. Algunas carteras se publicitan precisamente para eso.
- Insiders y snipers compran en el bloque del lanzamiento con información o con bots; su PnL no es copiable (nadie llega a ese bloque tras ver la operación).
- Wash trading y sybil: un mismo actor con muchas carteras infla su historial; carteras "limpias" pueden ser una sola.
- Quemado: una cartera deja de funcionar al hacerse pública o cambia de dirección.
- Estimación (sin cita): de un PnL publicado en un ranking, un seguidor con segundos de retraso reproduce una fracción pequeña, y en monedas nuevas posiblemente nada. Hay que medirlo; eso es justo la pieza 1.

## 3. Elegir carteras
Criterios (a mano, lenguaje llano):
1. Beneficio ya cobrado (vendido), no "en papel". Un gran % de ganancia en una moneda que no se puede vender no vale.
2. Muchas operaciones (50+) y varios meses de historia; no un par de golpes de suerte.
3. Ganancia repartida: que quitando la mejor operación siga ganando.
4. Tamaño propio similar al nuestro o mayor pero no enorme: si mueve el precio al comprar, no se puede copiar.
5. Tiempo de tenencia de minutos a días (copiable); no operaciones de 1 segundo.
6. Compra después de que la moneda tenga algo de mercado, no en el bloque del lanzamiento.
Banderas rojas:
- Win rate muy alto (>85 %) con pocas operaciones.
- Compra en el mismo segundo que el lanzamiento (sniper/insider).
- Fondos recibidos de otra cartera o de la del creador de la moneda.
- Beneficio concentrado en 1-2 monedas.
- Publicitada en canales de pago o en X con muchos seguidores.
- Sube de golpe en rankings recientes (mala racha de supervivencia).
- Vende en cuanto los seguidores compran (revisar si sus ventas coinciden con compras de copiadores).

## 4. Cortos (hechos)
- Jupiter Perps: mercados originales SOL, ETH, wBTC (modelo JLP); desde 22-sep se añadieron HYPE, ZEC, JUP y acciones tokenizadas con orderbook GUM, hasta 20x. https://docs.jup.ag/user-docs/trade/perps-and-jlp/faq y https://solanacompass.com/news/jupiter-perps-adds-six-markets-including-tokenized-spacex-hype-and-zec-via-gum-orderbook
- Drift: perpetuos hasta 10x en tokens listados y pre-lanzamiento (sin lista de memecoins verificada). https://finance.yahoo.com/news/meme-coins-reflect-crypto-market-181631010.html
- Opinión: para memecoins pequeñas recién lanzadas no existe mercado de cortos listado. Solo las grandes (BONK, WIF, etc.) tienen perpetuos, y eso no lo he verificado aquí. Alternativas (préstamo y venta) casi no hay. Para tu caso realista: el "corto" es no comprar o salir antes; no un corto real. Que tendría que comprobarse en Drift y Flash.

## 5. Diseño de la pieza 1
- Guardar la transacción cruda (firma, slot, logs, saldos pre/post) antes de interpretar; reinterpretar luego.
- Clasificar swap frente a transferencia usando el cambio de saldos del token y del SOL, no el nombre de la instrucción; excluir mover fondos entre carteras propias.
- Medir latencia con tres relojes: slot/hora de bloque de la cartera, hora en que nuestro sistema la ve, y precio simulado de entrada. Registrar ambos tiempos, no suponer.
- Medir el movimiento de precio con el precio de la cartera frente al de la siguiente operación posible en N segundos (1, 3, 10, 30), por tamaño de ticket.
- Incluir comisiones fijas y propinas (tickets de 5 $: 2-4 %).
- Guardar también las carteras descartadas y las que desaparecen (evitar sesgo de supervivencia); fijar los criterios de selección antes de ver el resultado.
- Separar "el mercado se movió" de "mi retraso", y marcar operaciones en el bloque de lanzamiento.
