import { memo, useMemo, useState } from "react";
import { decisionState, NO_REASON, rejectionCounts, type DecisionState } from "../derive";
import { clockTime } from "../format";
import type { FeedState } from "../store";
import { Panel } from "./Panel";
import { MoreButton, Name, RowNote, SelectableRow, SelectedMark, useRowLimit } from "./tableParts";

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

interface DecisionRow {
  key: string;
  ts: string;
  market: string | null;
  state: DecisionState;
  reason: string | null; // verbatim reason_code
  details: string[];
}

function toRow(key: string, ts: string, d: Record<string, unknown>): DecisionRow {
  const details: string[] = [];
  for (const [label, name] of [["activado por", "tripped_by"], ["bloqueado por", "blocked_by"], ["detalle", "detail"]] as const) {
    const v = str(d[name]);
    if (v !== null) details.push(`${label}: ${v}`);
  }
  return { key, ts, market: str(d.market_id), state: decisionState(d), reason: str(d.reason_code), details };
}

const DecisionRowView = memo(function DecisionRowView({
  row: r,
  selected,
  onSelect,
}: {
  row: DecisionRow;
  selected: boolean;
  onSelect: (id: string) => void;
}) {
  const market = r.market;
  return (
    <SelectableRow selected={selected} onSelect={market === null ? null : () => onSelect(market)}>
      <th scope="row" className="num">
        <SelectedMark selected={selected} />
        {clockTime(r.ts)}
      </th>
      <td>{market === null ? "—" : <Name text={market} />}</td>
      <td className={`decision decision--${r.state}`}>
        {r.state === "unknown" ? (
          "—"
        ) : (
          <>
            <span aria-hidden="true">{r.state === "accepted" ? "✓" : "✕"} </span>
            {r.state === "accepted" ? "aceptada" : "rechazada"}
          </>
        )}
      </td>
      <td className="cell-trunc" title={r.reason ?? undefined}>
        {r.state === "rejected" ? (r.reason ?? NO_REASON) : (r.reason ?? "—")}
        {r.details.length > 0 ? (
          <span className="decision__detail" title={r.details.join(" · ")}>
            {r.details.join(" · ")}
          </span>
        ) : null}
      </td>
    </SelectableRow>
  );
});

export interface DecisionsProps {
  state: FeedState;
  selectedMarket: string | null;
  onSelect: (marketId: string) => void;
}

// The filter controls are always rendered in the same place so typing keeps
// focus while new frames arrive (no remount of the inputs).
export function Decisions({ state, selectedMarket, onSelect }: DecisionsProps) {
  const [onlyRejected, setOnlyRejected] = useState(false);
  const [asset, setAsset] = useState("");
  const decisions = state.decisions;

  const reasons = useMemo(() => rejectionCounts(decisions.values()), [decisions]);
  const filtered = useMemo(() => {
    const needle = asset.trim().toLowerCase();
    return [...decisions.entries()]
      .filter(([, e]) => {
        const d = e.msg.data;
        if (onlyRejected && decisionState(d) !== "rejected") return false;
        if (needle === "") return true;
        const id = str(d.market_id);
        return id !== null && id.toLowerCase().includes(needle);
      })
      .sort(([, a], [, b]) => b.ts - a.ts || b.seq - a.seq);
  }, [decisions, onlyRejected, asset]);

  const total = filtered.length;
  const lim = useRowLimit(total, `${onlyRejected}|${asset.trim().toLowerCase()}`);
  const rows = filtered.slice(0, lim.shown).map(([key, e]) => toRow(key, e.msg.ts, e.msg.data));

  return (
    <Panel id="decisions" title="Decisiones">
      <div className="filters">
        <label className="filters__item">
          <input type="checkbox" checked={onlyRejected} onChange={(e) => setOnlyRejected(e.target.checked)} /> Solo rechazos
        </label>
        <label className="filters__item">
          Asset{" "}
          <input type="text" value={asset} onChange={(e) => setAsset(e.target.value)} autoComplete="off" />
        </label>
      </div>
      {decisions.size === 0 ? (
        <p>Sin decisiones</p>
      ) : total === 0 ? (
        <p>Ninguna decisión coincide con los filtros</p>
      ) : (
        <div className="table-wrap">
          <table className="data-table">
            <caption>Decisiones de riesgo, las más recientes primero.</caption>
            <thead>
              <tr>
                <th scope="col">Hora (recepción)</th>
                <th scope="col">Asset</th>
                <th scope="col">Decisión</th>
                <th scope="col">Motivo</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <DecisionRowView key={r.key} row={r} selected={r.market !== null && r.market === selectedMarket} onSelect={onSelect} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      <RowNote shown={lim.shown} total={total} />
      {lim.canMore ? <MoreButton onClick={lim.more} /> : null}
      <h3 className="subhead">Motivos de rechazo más frecuentes</h3>
      <p className="note">Cuenta todas las decisiones recibidas, sin aplicar los filtros.</p>
      {reasons.length === 0 ? (
        <p>Sin rechazos</p>
      ) : (
        <ul className="reasons">
          {reasons.map((r) => (
            <li key={r.reason === null ? "\u0000none" : `r:${r.reason}`}>
              <span className="reasons__code">{r.reason ?? NO_REASON}</span> <span className="num">{r.count}</span>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
