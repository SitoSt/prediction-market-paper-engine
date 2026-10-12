import { useRef, useState, type KeyboardEvent } from "react";
import { addDecimalText, ageText, money } from "../format";
import type { Entry, FeedState } from "../store";
import { EquityCurve } from "./EquityCurve";
import { Panel } from "./Panel";

const SEP = "\u001f";
const LABEL = "Efectivo más reservado, sin valorar posiciones a mercado";

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

// Realized PnL of one run: the exact sum over its positions, only when every
// position reports it. A missing value is never treated as zero.
function realizedPnl(positions: Map<string, Entry>, runId: string): string | null {
  let sum: string | null = null;
  for (const e of positions.values()) {
    if (e.msg.data.run_id !== runId) continue;
    const v = str(e.msg.data.realized_pnl);
    if (v === null) return null;
    sum = addDecimalText(sum ?? "0", v);
    if (sum === null) return null;
  }
  return sum;
}

export function Portfolio({ state, now }: { state: FeedState; now: number }) {
  const [picked, setPicked] = useState<string | null>(null);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const runs = [...state.portfolios.keys()].sort();
  if (runs.length === 0) {
    return (
      <Panel id="portfolio" title="Cartera">
        <p>Sin datos de cartera</p>
      </Panel>
    );
  }

  const base = runs.map((run) => ({
    run,
    strategy: str(state.health.get(`run${SEP}${run}`)?.msg.data.strategy),
  }));
  const labelCount = new Map<string, number>();
  for (const b of base) labelCount.set(b.strategy ?? b.run, (labelCount.get(b.strategy ?? b.run) ?? 0) + 1);
  const tabs = base.map((b) => {
    const name = b.strategy ?? b.run;
    return { run: b.run, label: (labelCount.get(name) ?? 0) > 1 ? `${name} · ${b.run}` : name };
  });

  const currentIndex = Math.max(0, runs.indexOf(picked ?? runs[0]));
  const current = picked !== null && runs.includes(picked) ? picked : runs[0];
  const entry = state.portfolios.get(current)!;
  const cash = str(entry.msg.data.cash);
  const reserved = str(entry.msg.data.reserved);
  const total = cash !== null && reserved !== null ? addDecimalText(cash, reserved) : null;
  const pnl = realizedPnl(state.positions, current);
  const runHealth = state.health.get(`run${SEP}${current}`)?.msg.data;
  const status = str(runHealth?.status);
  const stopReason = str(runHealth?.stop_reason);
  const failed = status === "failed";
  const statusText =
    status === null
      ? null
      : failed
        ? `✕ Terminó con error${stopReason ? `: ${stopReason}` : ""}`
        : `Ejecución: ${status}${stopReason ? ` (${stopReason})` : ""}`;

  function onKeyDown(e: KeyboardEvent, index: number) {
    const last = runs.length - 1;
    const target =
      e.key === "ArrowRight" ? (index === last ? 0 : index + 1)
      : e.key === "ArrowLeft" ? (index === 0 ? last : index - 1)
      : e.key === "Home" ? 0
      : e.key === "End" ? last
      : null;
    if (target === null) return;
    e.preventDefault();
    setPicked(runs[target]);
    tabRefs.current[target]?.focus();
  }

  return (
    <Panel id="portfolio" title="Cartera">
      <div role="tablist" aria-label="Carteras por ejecución" className="tabs">
        {tabs.map((t, i) => (
          <button
            key={t.run}
            type="button"
            role="tab"
            id={`pf-tab-${i}`}
            ref={(el) => {
              tabRefs.current[i] = el;
            }}
            tabIndex={t.run === current ? 0 : -1}
            onKeyDown={(e) => onKeyDown(e, i)}
            aria-selected={t.run === current}
            aria-controls="pf-tabpanel"
            title={t.run}
            className="tabs__tab"
            onClick={() => setPicked(t.run)}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id="pf-tabpanel" tabIndex={0} aria-labelledby={`pf-tab-${currentIndex}`}>
        {statusText !== null && (
          <p className={failed ? "note run-status run-status--failed" : "note run-status"} data-testid="run-status" data-state={failed ? "failed" : "neutral"}>
            {statusText}
          </p>
        )}
        <dl className="kv">
          <div><dt>Efectivo</dt><dd className="num">{money(cash)}</dd></div>
          <div><dt>Reservado</dt><dd className="num">{money(reserved)}</dd></div>
          <div><dt>Efectivo + reservado</dt><dd className="num">{money(total)}</dd></div>
          <div><dt>PnL realizado</dt><dd className="num" data-testid="pnl">{pnl === null ? "—" : money(pnl, { sign: true })}</dd></div>
        </dl>
        <p className="note">{LABEL}</p>
        <p className="note">Actualizado {ageText(now - entry.ts)}</p>
        <EquityCurve series={state.equity.get(current) ?? []} />
      </div>
    </Panel>
  );
}
