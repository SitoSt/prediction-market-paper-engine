// Pure selectors over feed state. Nothing here reads the clock: `now` is
// always passed in (epoch ms).

import { decimalSortKeys, displayName } from "./format";
import type { Entry } from "./store";
import type { Message } from "./wire";

// UI threshold for "this source looks stale". It is a display choice only,
// not a go/no-go criterion of the research.
export const STALE_AFTER_MS = 120_000;

// Age of a message = now - message ts. Never read from dates inside data.
// Returns null when ts is not a valid timestamp.
export function messageAge(msg: Pick<Message, "ts">, now: number): number | null {
  const t = Date.parse(msg.ts);
  return Number.isNaN(t) ? null : now - t;
}

export type Freshness = "ok" | "stale" | "empty";

export interface SourceFreshness {
  name: string;
  state: Freshness;
  lastRecorded: string | null;
  ageMs: number | null;
  serverState: string | null; // verbatim state reported by the server
}

// One row per source in health.web.sources[]. No last_recorded means "empty"
// (no data yet), never "ok" or zero age.
export function sourceFreshness(health: Message | null | undefined, now: number): SourceFreshness[] {
  const sources = health?.data?.sources;
  if (!Array.isArray(sources)) return [];
  return sources.map((raw, i) => {
    const s = raw !== null && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
    const name = typeof s.source === "string" && s.source !== "" ? s.source : `fuente ${i + 1}`;
    const serverState = typeof s.state === "string" ? s.state : null;
    const rec = typeof s.last_recorded === "string" ? s.last_recorded : null;
    const t = rec === null ? NaN : Date.parse(rec);
    if (Number.isNaN(t)) return { name, state: "empty", lastRecorded: null, ageMs: null, serverState };
    const ageMs = now - t;
    return { name, state: ageMs > STALE_AFTER_MS ? "stale" : "ok", lastRecorded: rec, ageMs, serverState };
  });
}

// Newest first by message ts, ties by arrival order (later arrival first).
export function newestFirst(entries: Iterable<Entry>, limit?: number): Entry[] {
  const sorted = [...entries].sort((a, b) => b.ts - a.ts || b.seq - a.seq);
  return limit === undefined ? sorted : sorted.slice(0, limit);
}

// Label for rejections that carry no reason_code. The data layer keys that
// bucket by null (never by this text) so a real reason_code "sin motivo" is not
// merged with it; the view supplies the label.
export const NO_REASON = "sin motivo";

export interface ReasonCount {
  reason: string | null; // verbatim reason_code, null = rejected without one
  count: number;
}

export type DecisionState = "accepted" | "rejected" | "unknown";

// The single classification used by rows, filter and counts: only a real
// boolean counts. Missing or non-boolean `allowed` is neither accepted nor rejected.
export function decisionState(data: Record<string, unknown>): DecisionState {
  return data.allowed === true ? "accepted" : data.allowed === false ? "rejected" : "unknown";
}

// Rejection reasons by frequency, ties alphabetical (the no-reason bucket last
// among its ties), reason_code verbatim.
export function rejectionCounts(decisions: Iterable<Entry | Message>): ReasonCount[] {
  const counts = new Map<string | null, number>();
  for (const item of decisions) {
    const msg = "msg" in item ? item.msg : item;
    const d = msg.data;
    if (decisionState(d) !== "rejected") continue;
    const reason = typeof d.reason_code === "string" && d.reason_code !== "" ? d.reason_code : null;
    counts.set(reason, (counts.get(reason) ?? 0) + 1);
  }
  return [...counts]
    .map(([reason, count]) => ({ reason, count }))
    .sort((a, b) => {
      if (b.count !== a.count) return b.count - a.count;
      if (a.reason === b.reason) return 0;
      if (a.reason === null) return 1;
      if (b.reason === null) return -1;
      return a.reason < b.reason ? -1 : 1;
    });
}

export type SortDir = "asc" | "desc";

function field(e: Entry, key: string): string | null {
  const v = e.msg.data[key];
  return typeof v === "string" ? v : null;
}

const TEXT_KEYS: ReadonlySet<string> = new Set(["name", "network", "source"]);

// What the Assets row shows as the name: the name, else the pool address.
export function assetDisplayName(data: Record<string, unknown>): string | null {
  const n = data.name;
  if (typeof n === "string" && n !== "") return displayName(n);
  const p = data.pool_address;
  return typeof p === "string" && p !== "" ? displayName(p) : null;
}

// Displayed names that more than one asset in the set shares.
export function duplicateNames(assets: ReadonlyMap<string, Entry>): Set<string> {
  const seen = new Set<string>();
  const dup = new Set<string>();
  for (const e of assets.values()) {
    const n = assetDisplayName(e.msg.data);
    if (n === null) continue;
    if (seen.has(n)) dup.add(n);
    else seen.add(n);
  }
  return dup;
}

// Name for display: when the name is shared, a short pool-address suffix tells
// the assets apart ("Name · AAAA…WXYZ").
export function assetLabel(data: Record<string, unknown>, dup: ReadonlySet<string>): string | null {
  const n = assetDisplayName(data);
  if (n === null || !dup.has(n)) return n;
  const p = data.pool_address;
  if (typeof p !== "string" || p.length === 0) return n;
  const a = displayName(p);
  return a.length <= 8 ? `${n} · ${a}` : `${n} · ${a.slice(0, 4)}…${a.slice(-4)}`;
}

function textField(e: Entry, key: string): string | null {
  if (key === "name") return assetDisplayName(e.msg.data);
  const v = field(e, key);
  return v === null || v === "" ? null : v;
}

// Created once: case/accent-insensitive, locale-aware, no numeric collation.
const COLLATOR = new Intl.Collator(undefined, { sensitivity: "base", numeric: false });

// Stable sort of asset entries. `key` is a data field: name, network and
// source compare as text with Intl.Collator (name falls back to pool_address,
// as the table shows it), anything else as decimal text (price_usd,
// liquidity_usd, fdv_usd). The pseudo key "age" sorts by the message ts:
// ascending = newest message first. Missing values (null, absent, empty or
// invalid) are last in both directions.
export function sortAssets(assets: Iterable<Entry>, key: string, dir: SortDir): Entry[] {
  const sign = dir === "asc" ? 1 : -1;
  const list = [...assets];
  if (key === "age") {
    return list.sort((a, b) => -sign * (a.ts - b.ts));
  }
  const missing: Entry[] = [];
  if (TEXT_KEYS.has(key)) {
    const withValue: Array<{ e: Entry; v: string }> = [];
    for (const e of list) {
      const v = textField(e, key);
      if (v === null) missing.push(e);
      else withValue.push({ e, v });
    }
    withValue.sort((a, b) => sign * COLLATOR.compare(a.v, b.v));
    return [...withValue.map((x) => x.e), ...missing];
  }
  // Decorate-sort: each decimal is parsed once, then compared as a bigint.
  const keys = decimalSortKeys(list.map((e) => field(e, key)));
  const withValue: Array<{ e: Entry; k: bigint }> = [];
  list.forEach((e, i) => {
    const k = keys[i];
    if (k === null) missing.push(e);
    else withValue.push({ e, k });
  });
  withValue.sort((a, b) => (a.k < b.k ? -sign : a.k > b.k ? sign : 0));
  return [...withValue.map((x) => x.e), ...missing];
}
