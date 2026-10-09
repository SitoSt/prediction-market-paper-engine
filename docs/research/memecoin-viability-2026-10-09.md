# Viabilidad de meme coins para capital pequeño: evidencia externa (9-oct-2026)

Informe de un subagente de investigación web; **no es asesoramiento fiscal ni legal**. Marcas: **[V]** abierta en la fuente (vía resumen automático, no leída completa), **[R]** solo en un resumen o búsqueda, **[NE]** no encontrado. Las cifras de terceros no son nuestras mediciones.

## Qué dice la evidencia

**Rentabilidad de wallets (pump.fun, datos Dune).** CoinGecko Research: 56,8 % de wallets rentables en feb-2026, 70,0 % en mar, 73,3 % en abr-2026 (3,14 M de wallets activas; 65 % ganó 1-500 USD, 5,4 % más de 1.000 USD, 25,2 % perdió 1-500 USD) [V] https://www.coingecko.com/research/publications/pump-fun-traders-are-making-a-comeback. CoinGecko lo atribuye a que los perdedores se fueron (wallets activas de 5,2 M a 1,8 M entre may y dic-2025): sesgo de supervivencia, hipótesis suya. PnL realizado por wallet, sin costes de ejecución ni MEV. Serie anterior: 51,2 % (may-2024) y 38,8 % (nov-2024); solo 0,4 % de 13,4 M de wallets ha realizado más de 10.000 USD [R] (Decrypt, BeInCrypto); el fundador de pump.fun discute las cifras. No hay estudio revisado por pares de rentabilidad minorista, y "% de wallets rentables" no es "edge neto de costes de una estrategia replicable".

**Rugs y manipulación.** arXiv 2507.01963 (34.988 tokens meme, ETH/BSC/Solana/Base, 3 meses): 82,8 % de los tokens con retorno >100 % muestran señales de crecimiento artificial; más de 9,3 M USD de pérdidas realizadas [V, abstract, preprint]. arXiv 2603.24625: 76 % de 100.063 pools nuevos de Solana (H1-2025) clasificados como rug por patrones de comportamiento [V, abstract, preprint]; no es una tasa de pérdida para un trader. Solidus Labs (parte interesada): 98,6 % de más de 7 M de tokens de pump.fun acabaron sin valor (< 1.000 USD de liquidez) y ~93 % de 388.000 pools de Raydium con rasgos de "soft rug" [V] https://www.soliduslabs.com/reports/solana-rug-pulls-pump-dumps-crypto-compliance.

**MEV.** Helius (7-dic-2024 a 5-ene-2025): 1,55 M de sandwiches, ~13,4 M USD de beneficio, ~8,7 USD por ataque; víctimas sobre todo traders de memecoins [V] https://www.helius.dev/blog/solana-mev-report. El beneficio medio por ataque es del orden de nuestras órdenes de 10 USD. Pérdida media por víctima: [NE]. Datos comparables para Base: [NE].

**Costes de una ida y vuelta de 10 USD (composición del agente, no medida).** Red y tips de Solana: céntimos [R]. Comisión de pool: 1 % por lado en la curva de pump.fun, ~0,25 % en PumpSwap [R]. Base: 0,01-0,30 USD de gas [R]. Lo que domina es slippage/impacto en pool fino y el riesgo de sandwich y de no poder vender, no la comisión fija. Ninguna fuente seria mide el coste total de una ida y vuelta de 10 USD: [NE].

## España (no es asesoramiento)

- Permutas cripto-cripto: ganancia o pérdida patrimonial en IRPF, criterio FIFO (DGT V1604-18) [R]. Cada swap es hecho imponible; con muchas operaciones la contabilidad pesa. Compensación de pérdidas y regla antiaplicación de recompra: [NE]; consultar a un asesor.
- Modelo 721 (monedas virtuales en el extranjero): existe [V parcial, AEAT]; umbral de 50.000 EUR y plazo 1-ene a 31-mar solo en resúmenes [R]. Con 50-100 USD no se alcanzaría; si una wallet propia cuenta como "en el extranjero" es interpretativo y no se resolvió. Los modelos 172/173 son de los proveedores, no del particular [R].
- No se encontró una norma que prohíba a un particular operar meme coins en un DEX [R]. DGOJ ordenó bloquear Polymarket y Kalshi (26-may-2026) [R]: una fase live en Polymarket desde España está descartada sin asesoramiento; el paper sobre datos públicos sigue siendo posible.

## Términos de datos (a confirmar)

- GeckoTerminal: 30 llamadas/minuto, beta, sin autenticación [R]. Los términos de la API de CoinGecko exigen atribución visible, prohíben redistribuir, y piden **refrescar la caché cada 24 h y borrar los datos al terminar** [V]; no confirmado que apliquen a los endpoints públicos de GeckoTerminal. Nuestra grabación en SQLite durante días podría chocar con esa cláusula si aplica: **confirmar antes de publicar datos o resultados**.
- DexScreener: 60 req/min en el endpoint de perfiles [V]; 300 req/min para pairs solo en wrappers de terceros [R]; prohíbe revender y competir directamente con DEX Screener [R].

## Veredicto

La evidencia apoya que las meme coins nuevas son un entorno dominado por rugs y manipulación, y que el sandwich cuesta del orden de una orden pequeña. No apoya que un minorista con 50-100 USD tenga edge neto de costes: no hay estudio limpio que lo mida, y el 73 % de wallets rentables de abr-2026 puede ser sesgo de supervivencia sin costes. Lectura prudente: **mayoritariamente suma negativa tras costes y selección adversa, aunque no probado.** El resultado correcto con nuestros datos puede perfectamente ser no-go.

Alternativas de bajo riesgo con evidencia sólida: [NE] en esta ronda; no se recomienda nada sin fuente.
