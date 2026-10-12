// Per-asset pipeline stage, inferred from what the feed already holds per
// asset. The server's pipeline_event messages carry no asset, so they only
// draw pipeline-wide pulses; an asset's stage comes from its own decisions,
// fills and positions. Pure: no React, no clock (`now` is injected).
//
// Matching is by ADDRESS only: an asset's pool_address is its market, and a
// decision/fill/position belongs to it when its market_id (fills of meme
// trades: pool_address; positions also token_id) equals that address. These
// messages carry no network, so two networks sharing a pool_address cannot be
// told apart: they get the same stage. That is the documented behaviour.

import { isOpenPosition } from "../map/scene";
import { STALE_AFTER_MS } from "../derive";
import type { Entry, FeedState } from "../store";

export const STAGES = ["sources", "book", "strategy", "risk", "execution", "ledger"] as const;
export type Stage = (typeof STAGES)[number];

export const STAGE_LABELS: Record<Stage, string> = {
  sources: "Fuentes",
  book: "Libro",
  strategy: "Estrategia",
  risk: "Riesgo",
  execution: "Ejecución",
  ledger: "Ledger",
};

// Columns that never receive a per-asset stage (they only get pulses).
export const STAGE_NOTE: Partial<Record<Stage, string>> = {
  book: "sin dato por asset",
  strategy: "sin dato por asset",
};

// Interface constant, not a research criterion: how recent a decision or fill
// must be to place an asset in Risk/Execution. Strictly greater than this
// many ms old is NOT recent (same `>` boundary as STALE_AFTER_MS).
export const STAGE_WINDOW_MS = 60_000;

export interface StageInfo {
  stage: Stage;
  rejected: boolean; // the latest recent decision has allowed === false
  reasonCode: string | null; // its reason_code verbatim; only when rejected
  stale: boolean; // no tick, or older than STALE_AFTER_MS
  lastEventTs: number | null; // newest decision/fill/open-position ts for this market
}

export interface StageInput {
  poolAddress: string;
  decisions: Iterable<Entry>;
  fills: Iterable<Entry>;
  positions: Iterable<Entry>;
  now: number;
  tickTs?: number | null; // ts of the asset's latest tick; absent counts as stale
}

interface Latest {
  ts: number;
  seq: number;
  rejected: boolean;
  reasonCode: string | null;
}

interface Evidence {
  ledger: boolean;
  execution: boolean;
  decision: Latest | null; // latest recent decision or rejected meme trade (ts, then arrival)
  last: number | null;
}

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

const recent = (ts: number, now: number): boolean => Number.isFinite(now) && !(now - ts > STAGE_WINDOW_MS);

function latest(ev: Evidence, cand: Latest): void {
  const cur = ev.decision;
  if (!cur || cand.ts > cur.ts || (cand.ts === cur.ts && cand.seq > cur.seq)) ev.decision = cand;
}

function indexEvidence(decisions: Iterable<Entry>, fills: Iterable<Entry>, positions: Iterable<Entry>, now: number): Map<string, Evidence> {
  const by = new Map<string, Evidence>();
  const get = (id: string): Evidence => {
    let ev = by.get(id);
    if (!ev) by.set(id, (ev = { ledger: false, execution: false, decision: null, last: null }));
    return ev;
  };
  const seen = (ev: Evidence, ts: number): void => {
    if (ev.last === null || ts > ev.last) ev.last = ts;
  };
  for (const e of positions) {
    const d = e.msg.data;
    if (!isOpenPosition(d)) continue;
    for (const id of new Set([str(d.market_id), str(d.token_id)])) {
      if (id === null) continue;
      const ev = get(id);
      ev.ledger = true;
      seen(ev, e.ts);
    }
  }
  for (const e of fills) {
    const d = e.msg.data;
    for (const id of new Set([str(d.market_id), str(d.pool_address)])) {
      if (id === null) continue;
      const ev = get(id);
      seen(ev, e.ts);
      if (!recent(e.ts, now)) continue;
      // Meme trades carry a status: only "filled" (or no status: engine fills)
      // is execution; "rejected" is risk activity; "marked" (and anything
      // unknown) is neither.
      const status = d.status;
      if (status === undefined || status === null || status === "filled") ev.execution = true;
      else if (status === "rejected") latest(ev, { ts: e.ts, seq: e.seq, rejected: true, reasonCode: str(d.reason) });
    }
  }
  for (const e of decisions) {
    const id = str(e.msg.data.market_id);
    if (id === null) continue;
    const ev = get(id);
    seen(ev, e.ts);
    if (!recent(e.ts, now)) continue;
    const d = e.msg.data;
    // allowed that is not a boolean is neither accepted nor rejected.
    const rejected = d.allowed === false;
    latest(ev, { ts: e.ts, seq: e.seq, rejected, reasonCode: rejected ? str(d.reason_code) : null });
  }
  return by;
}

function resolve(ev: Evidence | undefined, tickTs: number | null | undefined, now: number): StageInfo {
  const stale = tickTs == null || now - tickTs > STALE_AFTER_MS;
  const lastEventTs = ev?.last ?? null;
  // Most advanced stage wins: ledger > execution > risk > sources.
  if (ev?.ledger) return { stage: "ledger", rejected: false, reasonCode: null, stale, lastEventTs };
  if (ev?.execution) return { stage: "execution", rejected: false, reasonCode: null, stale, lastEventTs };
  if (ev?.decision) {
    return { stage: "risk", rejected: ev.decision.rejected, reasonCode: ev.decision.reasonCode, stale, lastEventTs };
  }
  return { stage: "sources", rejected: false, reasonCode: null, stale, lastEventTs };
}

export function assetStage(input: StageInput): StageInfo {
  const idx = indexEvidence(input.decisions, input.fills, input.positions, input.now);
  return resolve(idx.get(input.poolAddress), input.tickTs, input.now);
}

// One pass over decisions/fills/positions for every asset; keyed by assetKey
// (network + pool_address, as state.assets).
export function assetStages(state: FeedState, now: number): Map<string, StageInfo> {
  const idx = indexEvidence(state.decisions.values(), state.fills.values(), state.positions.values(), now);
  const out = new Map<string, StageInfo>();
  for (const [key, entry] of state.assets) {
    const pool = str(entry.msg.data.pool_address);
    out.set(key, resolve(pool === null ? undefined : idx.get(pool), entry.ts, now));
  }
  return out;
}
