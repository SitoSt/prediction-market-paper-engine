import { memo } from "react";
import { clockTime, money, price, quantity } from "../format";
import type { FeedState } from "../store";
import { Panel } from "./Panel";
import { MoreButton, Name, RowNote, SelectableRow, SelectedMark, useRowLimit } from "./tableParts";

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

const SIDES: Record<string, string> = { buy: "Compra", sell: "Venta" };

interface FillRow {
  key: string;
  time: string | null;
  asset: string | null;
  side: string | null;
  quantity: string | null;
  price: string | null;
  fee: string | null;
  status: string | null;
}

// Engine fills and meme trades share the "fill" kind with different fields.
// The time shown is the message ts (reception), not data.filled_at/executed_at:
// it is what the table is sorted by and what the demo re-bases.
function normalise(key: string, ts: string, d: Record<string, unknown>): FillRow {
  const side = str(d.side);
  return {
    key,
    time: ts,
    asset: str(d.market_id) ?? str(d.pool_address),
    side: side === null ? null : (SIDES[side.toLowerCase()] ?? side),
    quantity: str(d.quantity),
    price: str(d.price) ?? str(d.price_usd),
    fee: str(d.fee) ?? str(d.fee_usd),
    status: str(d.status),
  };
}

const FillRowView = memo(function FillRowView({
  row: r,
  selected,
  onSelect,
}: {
  row: FillRow;
  selected: boolean;
  onSelect: (id: string) => void;
}) {
  const asset = r.asset;
  return (
    <SelectableRow selected={selected} onSelect={asset === null ? null : () => onSelect(asset)}>
      <th scope="row" className="num">
        <SelectedMark selected={selected} />
        {clockTime(r.time)}
      </th>
      <td>{r.asset === null ? "—" : <Name text={r.asset} />}</td>
      <td>{r.side ?? "—"}</td>
      <td className="num">{quantity(r.quantity)}</td>
      <td className="num">{price(r.price)}</td>
      <td className="num">{money(r.fee)}</td>
      <td className="cell-status" title={r.status ?? undefined}>{r.status ?? "—"}</td>
    </SelectableRow>
  );
});

export interface FillsProps {
  state: FeedState;
  selectedMarket: string | null;
  onSelect: (marketId: string) => void;
}

export function Fills({ state, selectedMarket, onSelect }: FillsProps) {
  const total = state.fills.size;
  const lim = useRowLimit(total);
  if (total === 0) {
    return (
      <Panel id="fills" title="Operaciones">
        <p>Sin operaciones</p>
      </Panel>
    );
  }
  const rows = [...state.fills.entries()]
    .sort(([, a], [, b]) => b.ts - a.ts || b.seq - a.seq)
    .slice(0, lim.shown)
    .map(([key, e]) => normalise(key, e.msg.ts, e.msg.data));
  return (
    <Panel id="fills" title="Operaciones">
      <div className="table-wrap">
        <table className="data-table">
          <caption>Operaciones simuladas, las más recientes primero.</caption>
          <thead>
            <tr>
              <th scope="col">Hora (recepción)</th>
              <th scope="col">Asset</th>
              <th scope="col">Lado</th>
              <th scope="col" className="num">Cantidad</th>
              <th scope="col" className="num">Precio</th>
              <th scope="col" className="num">Comisión</th>
              <th scope="col">Estado</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <FillRowView key={r.key} row={r} selected={r.asset !== null && r.asset === selectedMarket} onSelect={onSelect} />
            ))}
          </tbody>
        </table>
      </div>
      <RowNote shown={lim.shown} total={total} />
      {lim.canMore ? <MoreButton onClick={lim.more} /> : null}
    </Panel>
  );
}
