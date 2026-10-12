import { useState } from "react";
import { clockTime, compareDecimalText, money } from "../format";
import type { EquityPoint } from "../store";

const W = 600;
const H = 200;
const PAD = { left: 8, right: 8, top: 10, bottom: 10 };
const GRID_LINES = 4;
const MAX_FOCUSABLE = 40; // keyboard stops; the table below holds every point

// The ONLY place money text becomes a JS number, and only to position a point
// on the canvas. Nothing displayed is ever formatted from this value.
export function plotValue(text: string): number {
  return Number(text);
}

function isoOf(ts: number): string {
  return new Date(ts).toISOString();
}

export function EquityCurve({ series }: { series: EquityPoint[] }) {
  const [activeTs, setActiveTs] = useState<number | null>(null); // ts of the active point, never an index;
  if (series.length < 2) return <p className="curve__empty">Aún no hay curva</p>;

  const plotted = series.map((p) => plotValue(p.value));
  const finite = plotted.filter(Number.isFinite);
  let lo = finite.length ? Math.min(...finite) : 0;
  let hi = finite.length ? Math.max(...finite) : 0;
  if (hi === lo) {
    lo -= 1;
    hi += 1;
  }
  const t0 = series[0].ts;
  const span = series[series.length - 1].ts - t0 || 1;
  const x = (i: number) => PAD.left + ((series[i].ts - t0) / span) * (W - PAD.left - PAD.right);
  const y = (i: number) =>
    Number.isFinite(plotted[i])
      ? PAD.top + (1 - (plotted[i] - lo) / (hi - lo)) * (H - PAD.top - PAD.bottom)
      : H / 2;
  const points = series.map((_, i) => `${x(i).toFixed(1)},${y(i).toFixed(1)}`).join(" ");

  let minText = series[0].value;
  let maxText = series[0].value;
  for (const p of series) {
    if (compareDecimalText(p.value, minText) < 0) minText = p.value;
    if (compareDecimalText(p.value, maxText) > 0) maxText = p.value;
  }

  const step = Math.max(1, Math.ceil(series.length / MAX_FOCUSABLE));
  const stops = series.map((_, i) => i).filter((i) => i % step === 0 || i === series.length - 1);
  const active = activeTs === null ? -1 : series.findIndex((p) => p.ts === activeTs);
  const tip = active >= 0 ? series[active] : null;
  const tipX = active >= 0 ? Math.min(Math.max(x(active), 70), W - 70) : 0;
  const tipY = active >= 0 ? Math.max(y(active) - 30, 2) : 0;

  return (
    <div className="curve">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="curve__svg"
        role="img"
        aria-label={`Curva de efectivo más reservado, de ${money(minText)} a ${money(maxText)}`}
      >
        {Array.from({ length: GRID_LINES + 1 }, (_, k) => {
          const gy = PAD.top + (k / GRID_LINES) * (H - PAD.top - PAD.bottom);
          return <line key={k} x1={PAD.left} x2={W - PAD.right} y1={gy} y2={gy} stroke="var(--border)" strokeWidth="1" />;
        })}
        <polyline points={points} fill="none" stroke="var(--niebla)" strokeWidth="2" strokeLinejoin="round" />
        {stops.map((i) => (
          <circle
            key={series[i].ts}
            cx={x(i)}
            cy={y(i)}
            r={active === i ? 5 : 3}
            fill="var(--niebla)"
            tabIndex={0}
            aria-label={`${clockTime(isoOf(series[i].ts))}: ${money(series[i].value)}`}
            className="curve__point"
            onFocus={() => setActiveTs(series[i].ts)}
            onBlur={() => setActiveTs(null)}
            onMouseEnter={() => setActiveTs(series[i].ts)}
            onMouseLeave={() => setActiveTs(null)}
          />
        ))}
        {tip && (
          <g role="tooltip" transform={`translate(${tipX},${tipY})`}>
            <rect x="-66" y="-14" width="132" height="32" rx="4" fill="var(--surface)" stroke="var(--border)" />
            <text textAnchor="middle" y="-1" fill="var(--text)" fontSize="11">
              {clockTime(isoOf(tip.ts))}
            </text>
            <text textAnchor="middle" y="12" fill="var(--text)" fontSize="12" className="num">
              {money(tip.value)}
            </text>
          </g>
        )}
      </svg>
      <p className="curve__range">
        <span>Mín. {money(minText)}</span> <span>Máx. {money(maxText)}</span>
      </p>
      <details className="curve__table">
        <summary>Ver los datos de la curva</summary>
        <table>
          <caption>Efectivo más reservado, sin valorar posiciones a mercado</caption>
          <thead>
            <tr>
              <th scope="col">Hora</th>
              <th scope="col" className="num">Efectivo + reservado</th>
            </tr>
          </thead>
          <tbody>
            {series.map((p) => (
              <tr key={p.ts}>
                <td>{clockTime(isoOf(p.ts))}</td>
                <td className="num">{money(p.value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}
