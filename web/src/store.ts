// Feed state and its pure reducer. No React, no clock: `now` is always injected.
// Keyed kinds keep only the latest version per key (by message ts); capped
// kinds keep the most recent entries. A snapshot replaces everything.

import { addDecimalText } from "./format";
import { STAGES } from "./scene3d/stages";
import type { Frame, Message, Mode } from "./wire";

export const MAX_FILLS = 2000;
export const MAX_DECISIONS = 2000;
export const MAX_ASSETS = 5000;
export const MAX_EQUITY_POINTS = 500;
export const MAX_PIPELINE_EVENTS = 200;

// One pipeline pulse as the server inferred it. It carries no asset: it says
// the pipeline was active at `stage`, not which asset travelled through it.
export interface PipelineEvent {
  stage: string; // one of STAGES
  table: string;
  rowId: string; // row_id as text
  ts: number; // epoch ms of the message
  seq: number; // arrival number
}

// One point of the "cash + reserved" curve of a run. value is exact decimal text.
export interface EquityPoint {
  ts: number; // epoch ms of the portfolio message
  value: string;
}

// A stored message plus its arrival number, used to break ts ties
// ("newest by message ts, ties by arrival order").
export interface Entry {
  msg: Message;
  ts: number; // epoch ms parsed from msg.ts
  seq: number;
}

export interface FeedState {
  mode: Mode | null;
  portfolios: Map<string, Entry>; // run_id
  positions: Map<string, Entry>; // run_id + market_id + token_id
  fills: Map<string, Entry>; // run_id + fill_id (fill_id alone without run_id), or run_id + trade_id for meme trades; capped
  decisions: Map<string, Entry>; // run_id + intent_id, capped
  assets: Map<string, Entry>; // network + pool_address, capped
  equity: Map<string, EquityPoint[]>; // run_id -> cash + reserved series, capped
  health: Map<string, Entry>; // scope + run_id | month + provider
  epoch: number; // +1 per snapshot frame, never changed by deltas: consumers detect a reset by it
  pipelineCount: number; // valid pipeline_event messages seen (repeats included)
  pipelineEvents: PipelineEvent[]; // ring of the newest MAX_PIPELINE_EVENTS distinct pulses (stage+table+row_id), oldest first; a snapshot clears it
  dropped: number; // unknown kinds and malformed messages
  seq: number; // arrival counter
  lastFrameAt: number | null; // injected clock, ms
  connected: boolean;
}

export function initialState(): FeedState {
  return {
    mode: null,
    portfolios: new Map(),
    positions: new Map(),
    fills: new Map(),
    decisions: new Map(),
    assets: new Map(),
    equity: new Map(),
    health: new Map(),
    epoch: 0,
    pipelineCount: 0,
    pipelineEvents: [],
    dropped: 0,
    seq: 0,
    lastFrameAt: null,
    connected: false,
  };
}

export function setConnected(state: FeedState, connected: boolean): FeedState {
  return state.connected === connected ? state : { ...state, connected };
}

export function noteDropped(state: FeedState): FeedState {
  return { ...state, dropped: state.dropped + 1 };
}

const SEP = "\u001f";

function text(data: Record<string, unknown>, field: string): string | null {
  const v = data[field];
  return typeof v === "string" && v !== "" ? v : null;
}

function joined(data: Record<string, unknown>, fields: string[]): string | null {
  const parts: string[] = [];
  for (const f of fields) {
    const v = text(data, f);
    if (v === null) return null;
    parts.push(v);
  }
  return parts.join(SEP);
}

// The one place that builds the key of state.assets: network + pool_address.
// Null when either is missing.
export function assetKey(data: Record<string, unknown>): string | null {
  return joined(data, ["network", "pool_address"]);
}

type Bucket = "portfolios" | "positions" | "fills" | "decisions" | "assets" | "health";

function route(msg: Message): { bucket: Bucket; key: string } | "pipeline" | null {
  const d = msg.data;
  let bucket: Bucket;
  let key: string | null;
  switch (msg.kind) {
    case "portfolio":
      bucket = "portfolios";
      key = text(d, "run_id");
      break;
    case "position":
      bucket = "positions";
      key = joined(d, ["run_id", "market_id", "token_id"]);
      break;
    case "fill":
      bucket = "fills";
      // Engine fills carry fill_id; meme trades (same kind) only trade_id.
      key = text(d, "fill_id") !== null ? (joined(d, ["run_id", "fill_id"]) ?? text(d, "fill_id")) : (joined(d, ["run_id", "trade_id"]) === null ? null : "trade" + SEP + joined(d, ["run_id", "trade_id"]));
      break;
    case "decision":
      bucket = "decisions";
      key = joined(d, ["run_id", "intent_id"]);
      break;
    case "asset_tick":
      bucket = "assets";
      key = assetKey(d);
      break;
    case "health": {
      bucket = "health";
      const scope = text(d, "scope");
      if (scope === "web") key = scope;
      else if (scope === "run") key = joined(d, ["scope", "run_id"]);
      else if (scope === "api_calls") key = joined(d, ["scope", "month", "provider"]);
      else key = null;
      break;
    }
    case "pipeline_event":
      return "pipeline";
    default:
      return null;
  }
  return key === null ? null : { bucket, key };
}

const CAPS: Partial<Record<Bucket, number>> = {
  fills: MAX_FILLS,
  decisions: MAX_DECISIONS,
  assets: MAX_ASSETS,
};

// Fills and decisions are append-only facts: a repeat keeps its original
// arrival number. The other kinds are "latest version" and take the new one.
const KEEPS_ARRIVAL: ReadonlySet<Bucket> = new Set(["fills", "decisions"]);

function trim(map: Map<string, Entry>, cap: number): void {
  if (map.size <= cap) return;
  const oldestFirst = [...map.entries()].sort((a, b) => a[1].ts - b[1].ts || a[1].seq - b[1].seq);
  const excess = map.size - cap;
  for (let i = 0; i < excess; i++) map.delete(oldestFirst[i][0]);
}

// Appends the run's "cash + reserved" point. Same ts as the last point is a
// repeat (later arrival wins, no new point); money that does not parse adds
// nothing. A snapshot only carries the latest portfolio per run, so after a
// reconnect the curve restarts from that single point: acceptable by design.
function addEquityPoint(equity: Map<string, EquityPoint[]>, runId: string, ts: number, data: Record<string, unknown>): void {
  const cash = text(data, "cash");
  const reserved = text(data, "reserved");
  const value = cash === null || reserved === null ? null : addDecimalText(cash, reserved);
  if (value === null) return;
  const series = equity.get(runId) ?? [];
  const last = series[series.length - 1];
  let next: EquityPoint[];
  if (last && last.ts === ts) next = [...series.slice(0, -1), { ts, value }];
  else {
    next = [...series, { ts, value }];
    if (next.length > MAX_EQUITY_POINTS) next = next.slice(next.length - MAX_EQUITY_POINTS);
  }
  equity.set(runId, next);
}

function pipelineEvent(msg: Message, ts: number, seq: number): PipelineEvent | null {
  const d = msg.data;
  const stage = text(d, "stage");
  const table = text(d, "table");
  const raw = d.row_id;
  const rowId = typeof raw === "number" && Number.isFinite(raw) ? String(raw) : text(d, "row_id");
  if (stage === null || table === null || rowId === null) return null;
  if (!(STAGES as readonly string[]).includes(stage)) return null;
  return { stage, table, rowId, ts, seq };
}

function apply(base: FeedState, frame: Frame): FeedState {
  const next: FeedState = { ...base, mode: frame.mode };
  const copied = new Set<Bucket>();
  const touched = new Set<Bucket>();
  let equityCopied = false;
  let ring: PipelineEvent[] | null = null; // copy of base.pipelineEvents, made on first write
  let ringKeys: Set<string> | null = null;
  for (const msg of frame.messages) {
    const ts = typeof msg?.ts === "string" ? Date.parse(msg.ts) : NaN;
    const target = msg && typeof msg === "object" && msg.data && typeof msg.data === "object" && !Number.isNaN(ts)
      ? route(msg)
      : null;
    if (target === null) {
      next.dropped += 1;
      continue;
    }
    if (target === "pipeline") {
      // Valid pulses are idempotent on stage+table+row_id: a repeat is seen
      // (pipelineCount) but neither re-appended nor given a new arrival number.
      const ev = pipelineEvent(msg, ts, next.seq + 1);
      if (ev === null) {
        next.dropped += 1;
        continue;
      }
      next.pipelineCount += 1;
      // A snapshot only carries past pulses: counted, never stored (they must not animate).
      if (frame.type === "snapshot") continue;
      if (ring === null || ringKeys === null) {
        ring = [...base.pipelineEvents];
        ringKeys = new Set(ring.map((e) => [e.stage, e.table, e.rowId].join(SEP)));
      }
      const id = [ev.stage, ev.table, ev.rowId].join(SEP);
      if (ringKeys.has(id)) continue;
      next.seq += 1;
      ringKeys.add(id);
      ring.push(ev);
      if (ring.length > MAX_PIPELINE_EVENTS) {
        const gone = ring.splice(0, ring.length - MAX_PIPELINE_EVENTS);
        for (const g of gone) ringKeys.delete([g.stage, g.table, g.rowId].join(SEP));
      }
      next.pipelineEvents = ring;
      continue;
    }
    const { bucket, key } = target;
    if (!copied.has(bucket)) {
      next[bucket] = new Map(base[bucket]);
      copied.add(bucket);
    }
    const map = next[bucket];
    const existing = map.get(key);
    // An older message never overwrites a newer one; an equal ts is a repeat
    // or a later correction, and the later arrival wins.
    if (existing && existing.ts > ts) continue;
    next.seq += 1;
    const seq = existing && KEEPS_ARRIVAL.has(bucket) ? existing.seq : next.seq;
    map.set(key, { msg, ts, seq });
    touched.add(bucket);
    if (bucket === "portfolios") {
      if (!equityCopied) {
        next.equity = new Map(base.equity);
        equityCopied = true;
      }
      addEquityPoint(next.equity, key, ts, msg.data);
    }
  }
  for (const bucket of touched) {
    const cap = CAPS[bucket];
    if (cap !== undefined) trim(next[bucket], cap);
  }
  return next;
}

export function applyFrame(state: FeedState, frame: Frame, now: number): FeedState {
  const base =
    frame.type === "snapshot"
      ? { ...initialState(), connected: state.connected, epoch: state.epoch + 1 }
      : state;
  const next = apply(base, frame);
  next.lastFrameAt = now;
  return next;
}
