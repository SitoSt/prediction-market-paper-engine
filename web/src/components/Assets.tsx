import { memo, useMemo, useState } from "react";
import { assetLabel, duplicateNames, messageAge, sortAssets, STALE_AFTER_MS, type SortDir } from "../derive";
import { ageText, money, price } from "../format";
import type { Entry, FeedState } from "../store";
import { Panel } from "./Panel";
import { Name, RowNote, SelectableRow, SelectedMark } from "./tableParts";

export const MAX_ASSET_ROWS = 300;

type Align = "text" | "num";

interface Column {
  id: string; // sort key understood by derive.sortAssets
  label: string;
  align: Align;
  firstDir: SortDir; // direction of the first click
}

const COLUMNS: readonly Column[] = [
  { id: "name", label: "Nombre", align: "text", firstDir: "asc" },
  { id: "network", label: "Red", align: "text", firstDir: "asc" },
  { id: "price_usd", label: "Precio (USD)", align: "num", firstDir: "desc" },
  { id: "liquidity_usd", label: "Liquidez (USD)", align: "num", firstDir: "desc" },
  { id: "fdv_usd", label: "FDV (USD)", align: "num", firstDir: "desc" },
  { id: "source", label: "Fuente", align: "text", firstDir: "asc" },
  { id: "age", label: "Último dato", align: "text", firstDir: "asc" },
];

interface SortState {
  key: string;
  dir: SortDir;
}

const DEFAULT_SORT: SortState = { key: "liquidity_usd", dir: "desc" };

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

// Freshness is text plus a symbol, never colour alone.
function freshness(ageMs: number | null): { symbol: string; word: string } {
  if (ageMs === null) return { symbol: "○", word: "sin dato" };
  return ageMs > STALE_AFTER_MS ? { symbol: "▲", word: "antiguo" } : { symbol: "●", word: "al día" };
}

interface AssetRowProps {
  rowKey: string;
  entry: Entry;
  name: string | null;
  selected: boolean;
  onSelect: (key: string) => void;
  symbol: string;
  word: string;
  age: string;
}

// Props are all stable primitives or the store's Entry (same identity while the
// asset did not change), so a frame touching other assets skips this row.
const AssetRow = memo(function AssetRow({ rowKey, entry, name, selected, onSelect, symbol, word, age }: AssetRowProps) {
  const d = entry.msg.data;
  return (
    <SelectableRow selected={selected} onSelect={() => onSelect(rowKey)}>
      <th scope="row" className="asset-name">
        <SelectedMark selected={selected} />
        {name === null ? "—" : <Name text={name} />}
      </th>
      <td>{str(d.network) ?? "—"}</td>
      <td className="num">{price(str(d.price_usd))}</td>
      <td className="num">{money(str(d.liquidity_usd))}</td>
      <td className="num">{money(str(d.fdv_usd))}</td>
      <td className="asset-source">{str(d.source) ?? "—"}</td>
      <td>
        <span aria-hidden="true">{symbol} </span>
        {word}, {age}
      </td>
    </SelectableRow>
  );
});

export interface AssetsProps {
  state: FeedState;
  now: number;
  selectedKey: string | null;
  onSelect: (key: string) => void;
}

export function Assets({ state, now, selectedKey, onSelect }: AssetsProps) {
  const [sort, setSort] = useState<SortState>(DEFAULT_SORT);
  const assets = state.assets;
  const sorted = useMemo(() => {
    const keyOf = new Map<Entry, string>();
    for (const [k, e] of assets) keyOf.set(e, k);
    return sortAssets(assets.values(), sort.key, sort.dir).map((e) => ({ key: keyOf.get(e) as string, entry: e }));
  }, [assets, sort]);

  const dup = useMemo(() => duplicateNames(assets), [assets]);
  const total = sorted.length;
  if (total === 0) {
    return (
      <Panel id="assets" title="Assets">
        <p>Sin assets</p>
      </Panel>
    );
  }
  const rows = sorted.slice(0, MAX_ASSET_ROWS);

  function clickHeader(col: Column) {
    setSort((s) => (s.key === col.id ? { key: s.key, dir: s.dir === "asc" ? "desc" : "asc" } : { key: col.id, dir: col.firstDir }));
  }

  return (
    <Panel id="assets" title="Assets">
      <div className="table-wrap">
        <table className="data-table assets-table">
          <caption>Pools vigilados. «Último dato» se mide según la recepción del dato, no según fechas dentro del dato.</caption>
          <thead>
            <tr>
              {COLUMNS.map((col) => {
                const active = sort.key === col.id;
                const ariaSort = active ? (sort.dir === "asc" ? "ascending" : "descending") : "none";
                return (
                  <th key={col.id} scope="col" className={col.align === "num" ? "num" : undefined} aria-sort={ariaSort}>
                    <button type="button" className="sort-button" onClick={() => clickHeader(col)}>
                      {col.label}
                      <span aria-hidden="true">{active ? (sort.dir === "asc" ? " ↑" : " ↓") : ""}</span>
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {rows.map(({ key, entry }) => {
              const ageMs = messageAge(entry.msg, now);
              const f = freshness(ageMs);
              return (
                <AssetRow
                  key={key}
                  rowKey={key}
                  entry={entry}
                  name={assetLabel(entry.msg.data, dup)}
                  selected={key === selectedKey}
                  onSelect={onSelect}
                  symbol={f.symbol}
                  word={f.word}
                  age={ageText(ageMs)}
                />
              );
            })}
          </tbody>
        </table>
      </div>
      <RowNote shown={rows.length} total={total} />
    </Panel>
  );
}
