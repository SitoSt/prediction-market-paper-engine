import { sourceFreshness, type Freshness } from "../derive";
import { ageText, clockTime } from "../format";
import type { FeedState } from "../store";

export interface TopBarProps {
  state: FeedState;
  disconnectedSince: number | null; // epoch ms
  now: number; // epoch ms, injected by the parent
}

const W4_HINT = "Disponible cuando el operador v2 grabe su latido (W4)";

// Distinct shapes so the state never depends on color alone.
const SYMBOL: Record<Freshness, string> = { ok: "●", stale: "▲", empty: "○" };

function isError(serverState: string | null): boolean {
  return serverState !== null && serverState.startsWith("error");
}

function stateLabel(state: Freshness, ageMs: number | null, serverState: string | null): string {
  if (isError(serverState)) return "con error";
  if (state === "ok") return `ok, ${ageText(ageMs)}`;
  if (state === "stale") return `sin novedades ${ageText(ageMs)}`;
  return "sin datos";
}

// Latest month only (ISO "YYYY-MM" sorts lexicographically).
function apiUsage(state: FeedState): { month: string | null; text: string } {
  const rows: { month: string; text: string }[] = [];
  for (const entry of state.health.values()) {
    const { scope, month, provider, calls } = entry.msg.data;
    if (scope !== "api_calls" || typeof month !== "string" || typeof provider !== "string") continue;
    if (typeof calls === "number" || typeof calls === "string") rows.push({ month, text: `${provider}: ${calls}` });
  }
  if (rows.length === 0) return { month: null, text: "—" };
  const latest = rows.reduce((m, r) => (r.month > m ? r.month : m), rows[0].month);
  return { month: latest, text: rows.filter((r) => r.month === latest).map((r) => r.text).join(", ") };
}

function modeLabel(mode: FeedState["mode"]): string | null {
  if (mode === "demo") return "DEMO (datos grabados)";
  if (mode === "synthetic") return "SINTÉTICO (datos inventados)";
  return null;
}

export function TopBar({ state, disconnectedSince, now }: TopBarProps) {
  const health = state.health.get("web")?.msg ?? null;
  const sources = sourceFreshness(health, now);
  const serverErrors = typeof health?.data.errors === "number" && Number.isFinite(health.data.errors) ? health.data.errors : 0;
  const dropped = state.dropped + Math.max(0, serverErrors);
  const api = apiUsage(state);
  const label = modeLabel(state.mode);
  const offline = !state.connected;

  let connection: string | null = null;
  if (offline) {
    connection =
      disconnectedSince === null
        ? "Conectando…"
        : `Sin conexión desde ${clockTime(new Date(disconnectedSince).toISOString())}`;
  }

  return (
    <header className="topbar">
      <h1 className="sr-only">Prediction engine, panel de vigilancia (paper)</h1>
      <div className="topbar__badges">
        <span className="badge badge--paper">PAPER</span>
        {label !== null && <span className="badge badge--mode">{label}</span>}
        <div role="status" className="topbar__status">
          {connection !== null && <span className="badge badge--offline">{connection}</span>}
        </div>
      </div>
      <p className="topbar__notice">Sin evaluación válida hasta el nuevo corte</p>
      <div className="topbar__indicators" aria-disabled={offline ? "true" : undefined}>
        {offline && <span className="topbar__stale">Datos no actuales</span>}
        <ul className="topbar__sources" aria-label="Frescura de las fuentes">
          {sources.map((s) => (
            <li key={s.name} className={`src src--${s.state}`}>
              <span className="src__symbol" aria-hidden="true">
                {isError(s.serverState) ? "✕" : SYMBOL[s.state]}
              </span>
              <span className="src__name">{s.name}</span>
              <span className="src__state">{stateLabel(s.state, s.ageMs, s.serverState)}</span>
            </li>
          ))}
        </ul>
        {dropped > 0 && <span className="topbar__dropped">Datos descartados: {dropped}</span>}
        <span className="topbar__item" title={W4_HINT}>
          <span>Latido del operador</span> <span>—</span>
        </span>
        <span className="topbar__item" title={W4_HINT}>
          <span>Kill switch</span> <span>—</span>
        </span>
        <span className="topbar__item">
          <span>{api.month === null ? "Uso de API" : `Uso de API (${api.month})`}</span> <span>{api.text}</span>
        </span>
      </div>
    </header>
  );
}
