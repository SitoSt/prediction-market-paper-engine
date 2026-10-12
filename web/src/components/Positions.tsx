import { clockTime, money, price, quantity } from "../format";
import { newestFirst } from "../derive";
import type { FeedState } from "../store";
import { Panel } from "./Panel";
import { MoreButton, Name, RowNote, SelectableRow, SelectedMark, useRowLimit } from "./tableParts";

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

export interface PositionsProps {
  state: FeedState;
  selectedMarket: string | null;
  onSelect: (marketId: string) => void;
}

export function Positions({ state, selectedMarket, onSelect }: PositionsProps) {
  const rows = newestFirst(state.positions.values());
  const lim = useRowLimit(rows.length);
  if (rows.length === 0) {
    return (
      <Panel id="positions" title="Posiciones">
        <p>Sin posiciones</p>
      </Panel>
    );
  }
  return (
    <Panel id="positions" title="Posiciones">
      <div className="table-wrap">
        <table className="data-table">
          <caption>Posiciones abiertas y cerradas, las más recientes primero. El PnL es el realizado, sin valorar a mercado.</caption>
          <thead>
            <tr>
              <th scope="col">Asset</th>
              <th scope="col">Resultado</th>
              <th scope="col" className="num">Cantidad</th>
              <th scope="col" className="num">Coste base</th>
              <th scope="col" className="num">PnL realizado</th>
              <th scope="col" className="num">Precio de marca</th>
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, lim.shown).map((e) => {
              const d = e.msg.data;
              const market = str(d.market_id);
              const selected = market !== null && market === selectedMarket;
              const key = [d.run_id, d.market_id, d.token_id].join("\u001f");
              return (
                <SelectableRow key={key} selected={selected} onSelect={market === null ? null : () => onSelect(market)}>
                  <th scope="row">
                    <SelectedMark selected={selected} />
                    {market === null ? "—" : <Name text={market} />}
                  </th>
                  <td>{str(d.outcome) ?? "—"}</td>
                  <td className="num">{quantity(str(d.quantity))}</td>
                  <td className="num">{money(str(d.cost_basis))}</td>
                  <td className="num">{money(str(d.realized_pnl), { sign: true })}</td>
                  <td className="num" title={str(d.marked_at) ? `Marcado a las ${clockTime(str(d.marked_at))}` : undefined}>
                    {price(str(d.mark_price))}
                  </td>
                </SelectableRow>
              );
            })}
          </tbody>
        </table>
      </div>
      <RowNote shown={lim.shown} total={rows.length} />
      {lim.canMore ? <MoreButton onClick={lim.more} /> : null}
    </Panel>
  );
}
