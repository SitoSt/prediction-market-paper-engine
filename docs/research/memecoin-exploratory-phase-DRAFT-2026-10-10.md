# Fase exploratoria de meme coins (BORRADOR, 10-oct-2026)

**Estado:** el usuario aprobó el esquema general el 10-oct-2026 (cartera con stop loss, take profit y corte del día; un día de BigQuery). Los números concretos de abajo son **propuestas provisionales**: se fijan por escrito **antes** de mirar los datos nuevos, y se cambian solo con un commit aparte y motivo.

Esto **no sustituye** a `memecoin-go-no-go.md` (500+ entradas, 4+ semanas, mejor que `random_eligible`), que sigue siendo el único criterio para decir "merece la pena seguir". Esta fase solo sirve para **medir cuántas monedas acaban en rug, cuánto cuestan las operaciones y si la mecánica funciona**. Un buen resultado aquí **no demuestra rentabilidad**.

## Objetivo de la fase

1. Medir **cuántas monedas nuevas hacen rug** y si algo las distingue de las buenas (liquidez, edad, cuánta gente compra...). Más adelante se podría añadir lo que se diga en redes, con ayuda de IA.
2. Medir **cuánto se mueve el precio entre que decidimos y que nos ejecutan** (con ejecución de 1 a 5 segundos).
3. Comprobar con una cartera paper si las reglas de abajo protegen el capital.

## La cartera (paper)

- Capital inicial: **0,2 SOL (~22 $ con SOL a ~109 $)**. Objetivo principal: **no perderlo**; si crece, se reinvierte.
- Entrada: una parte pequeña del capital por moneda (propuesta: **0,05 SOL, un cuarto**). Si la cartera crece, la entrada crece; si baja, se achica.
- Varias monedas a la vez, para que un rug no se lleve todo.
- **Stop loss** (vender si baja): propuesta ~25 %.
- **Take profit** (vender y asegurar si sube): propuesta ~50 %.
- **Corte del día:** si la cartera baja ~30 % en total, se para la sesión.
- Una entrada por moneda y ejecución (regla ya existente).
- **Aviso:** el stop loss no protege de un rug (el precio puede hundirse antes de poder vender). Lo que protege es entrar con poco, repartir y filtrar.

## Filtros de entrada (propuesta, se calibra con datos nuevos)

- **Liquidez mínima:** el dinero que hay dentro del pool. Con poco dinero, nuestra propia compra mueve el precio y salir cuesta caro. Propuesta: **5.000 $**, que deja pasar solo a ~14 % de los pools vistos.
- Solo monedas con **actividad reciente** (el colector actual gasta peticiones en monedas muertas).

## Qué es un rug (definición fijada antes de medir)

Caída del **80 % o más** del precio o del dinero del pool en menos de **30 minutos** desde la entrada. **No** se cuenta como rug la "graduación" de pump.fun (donde el dinero de la curva pasa a otro pool). Si no se puede vender, cuenta como pérdida total.

## Cuánto cuesta operar (con las comisiones por defecto del proyecto, que son **suposiciones**: DEX 0,5 %, red 0,05 $ por operación)

Comprar y vender 5 $ cuesta ~3–4 % ida y vuelta en pools de 2,5–20 k$; 2 $ cuesta ~6 %; 10 $, ~2–3,5 %. El movimiento esperado de una moneda tiene que superar eso con holgura antes de contar rugs.

## Datos de BigQuery (decisión: un día)

- **Día elegido (propuesta): viernes 9-oct-2026** (UTC). Día tranquilo (SOL entre 108 y 110 $) y coincide con nuestro colector desde las 18:20, lo que permite contrastar.
- Coste: ~153 GB (cota máxima), ~15 % de la cuota mensual gratuita. **Un día es una sola "mañana de mercado": conclusiones provisionales.** Se pediría un segundo día solo si el primero sale raro.
- Lo que se extrae se **guarda en nuestro ordenador**; no se vuelve a escanear BigQuery para analizar. Antes de ejecutar: dry-run y `--maximum_bytes_billed`, y confirmación del coste.
- Medido: sin filtro, un día de `Transactions` cuesta 146–253 GB según columnas; por firma suelta ~40 MB. Reservas solo salen de `post_token_balances` (piloto PumpSwap: error de precio < 0,3 %). Para pump.fun la reconstrucción de la curva está **sin probar**.

## Cuándo paramos (provisional)

- Si lo que cuesta cada entrada supera lo que gana de media, se para.
- Si la proporción de rugs medida es tan alta que, con el capital repartido, la pérdida esperada se come la cartera sin ninguna ventaja visible, se para.
- La tasa de rug medida solo sustituye a la suposición del proyecto (0,10 y 0,30) tras describir sus sesgos (monedas que mueren antes de verlas; pump.fun vs PumpSwap).

## Qué no cuenta como evidencia

Cualquier resultado de 1–2 días o de pocas entradas. Con 0,2 SOL el número de operaciones es muy bajo y la suerte pesa más que la estrategia. Sirve para comprobar el funcionamiento, medir costes y definir bien los rugs.
