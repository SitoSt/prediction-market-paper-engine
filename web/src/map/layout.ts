// Pure, deterministic layout of the asset map: one island per network, one
// node per pool. A node's position does not depend on liquidity rank: nodes
// are placed in a fixed order (key hash, then key), each taking the sunflower
// slot its key hashes to, or the next acceptable probe when that slot is
// taken or crowds a node placed before it. Adding a pool therefore moves only
// nodes placed after it that collided with it or sat within SEPARATION of it
// (a pool that falls out of the 300 drawn can also free a slot). Only the
// radius is rank-based. A NEW network re-places the islands (known limitation).
// No Math.random, no clock, no DOM.

import { compareDecimalText } from "../format";
import type { Entry } from "../store";

export const MAX_NODES = 300;
export const MIN_RADIUS = 3;
export const MAX_RADIUS = 22;

const SLOTS = 4096; // sunflower slots per island; a key picks one by hash
const GOLDEN = Math.PI * (3 - Math.sqrt(5));
const MARGIN = 26; // room around islands for the network name
const FILL = 0.92; // nodes sit within this fraction of the island radius
const SEPARATION = 0.15; // preferred distance between nodes, as a fraction of the island radius
const PROBES = 14;
const STRIDE = 1297; // odd, so it is coprime with SLOTS
const GAP = 1.12; // islands keep this factor of separation

export interface MapSize {
  width: number;
  height: number;
}

export interface LayoutNode {
  key: string;
  network: string;
  x: number;
  y: number;
  r: number;
}

export interface Island {
  network: string;
  cx: number;
  cy: number;
  radius: number;
  count: number; // drawn nodes
}

export interface Layout {
  nodes: LayoutNode[]; // most liquid first (liquidity ties by key)
  islands: Island[]; // by network name
  hidden: number; // assets beyond MAX_NODES ("y N más")
}

// 32-bit FNV-1a.
export function fnv1a(text: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

const DECIMAL = /^\+?(\d*)\.?(\d*)(?:[eE]([+-]?\d{1,6}))?$/;

// The ONLY place where recorded liquidity text becomes a plain JS number, and
// only as a bounded drawing size in pixels (guardrail whitelist: this
// function). It does not call Number(): the order of magnitude is read from
// the digits. Missing, invalid, zero or negative text gives MIN_RADIUS.
// Mapping: log10 of liquidity from 3 (1 000) to 7 (10 000 000) maps onto the
// radius range with a square-root curve so small pools stay distinguishable.
export function radiusFromLiquidity(text: string | null | undefined): number {
  if (typeof text !== "string") return MIN_RADIUS;
  const m = DECIMAL.exec(text.trim());
  if (!m) return MIN_RADIUS;
  const [, intPart, fracPart, expText] = m;
  const digits = intPart + fracPart;
  let first = 0;
  while (first < digits.length && digits.charCodeAt(first) === 48) first++;
  if (first === digits.length) return MIN_RADIUS;
  let exp = 0;
  if (expText !== undefined) {
    const neg = expText.charCodeAt(0) === 45;
    for (let i = neg || expText.charCodeAt(0) === 43 ? 1 : 0; i < expText.length; i++) exp = exp * 10 + (expText.charCodeAt(i) - 48);
    if (neg) exp = -exp;
  }
  const d0 = digits.charCodeAt(first) - 48;
  const d1 = first + 1 < digits.length ? digits.charCodeAt(first + 1) - 48 : 0;
  const mantissa = d0 + d1 / 10; // 1.0 .. 9.9
  const log10 = intPart.length - 1 - first + exp + Math.log10(mantissa);
  const t = Math.min(1, Math.max(0, (log10 - 3) / 4));
  return MIN_RADIUS + (MAX_RADIUS - MIN_RADIUS) * Math.sqrt(t);
}

// FNV-1a keeps the low bits of similar keys ("SYN-01", "SYN-02") correlated,
// which clumps nodes on a few sunflower arms; a murmur-style finaliser makes
// every key bit reach every slot bit.
export function slotHash(text: string): number {
  let h = fnv1a(text);
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  h = Math.imul(h, 0xc2b2ae35);
  h ^= h >>> 16;
  return h >>> 0;
}

function feasible(count: number, w: number, h: number, ri: number): { cx: number; cy: number }[] | null {
  const rx = w / 2 - MARGIN - ri;
  const ry = h / 2 - MARGIN - ri;
  if (rx < 0 || ry < 0) return null;
  const centers: { cx: number; cy: number }[] = [];
  for (let i = 0; i < count; i++) {
    if (count === 1) {
      centers.push({ cx: w / 2, cy: h / 2 });
      continue;
    }
    const a = (2 * Math.PI * i) / count + (count === 2 ? Math.PI : -Math.PI / 2);
    centers.push({ cx: w / 2 + rx * Math.cos(a), cy: h / 2 + ry * Math.sin(a) });
  }
  for (let i = 0; i < count; i++) {
    for (let j = i + 1; j < count; j++) {
      if (Math.hypot(centers[i].cx - centers[j].cx, centers[i].cy - centers[j].cy) < 2 * ri * GAP) return null;
    }
  }
  return centers;
}

// Island centres sit on an ellipse inside the canvas; the largest radius that
// keeps them apart and on screen is found by bisection (deterministic).
function placeIslands(networks: string[], w: number, h: number): { radius: number; centers: { cx: number; cy: number }[] } {
  let lo = 4;
  let hi = Math.max(lo, Math.min(w, h) / 2 - MARGIN);
  let best = feasible(networks.length, w, h, lo) ?? [];
  if (best.length === 0 && networks.length > 0) {
    best = networks.map(() => ({ cx: w / 2, cy: h / 2 }));
    return { radius: lo, centers: best };
  }
  const top = feasible(networks.length, w, h, hi);
  if (top) return { radius: hi, centers: top };
  for (let i = 0; i < 24; i++) {
    const mid = (lo + hi) / 2;
    const c = feasible(networks.length, w, h, mid);
    if (c) {
      lo = mid;
      best = c;
    } else hi = mid;
  }
  return { radius: lo, centers: best };
}

function liquidityOf(e: Entry): string | null {
  const v = e.msg.data.liquidity_usd;
  return typeof v === "string" ? v : null;
}

// Most liquid first; missing or invalid liquidity last.
export function byLiquidityDesc(a: string | null, b: string | null): number {
  const missingA = compareDecimalText(a, null) >= 0;
  const missingB = compareDecimalText(b, null) >= 0;
  if (missingA || missingB) return missingA === missingB ? 0 : missingA ? 1 : -1;
  return compareDecimalText(b, a);
}

function slotPoint(slot: number, radius: number): [number, number] {
  const rho = FILL * radius * Math.sqrt((slot + 0.5) / SLOTS);
  const angle = slot * GOLDEN;
  return [rho * Math.cos(angle), rho * Math.sin(angle)];
}

export function rankedRadii(drawn: { liq: string | null; network: string }[], islands: Island[]): number[] {
  const n = drawn.length;
  const radius = islands.length > 0 ? Math.min(...islands.map((i) => i.radius)) : 0;
  const ceiling = Math.max(MIN_RADIUS + 4, Math.min(MAX_RADIUS, 0.085 * radius, (0.9 * radius) / Math.sqrt(Math.max(1, n))));
  const out: number[] = [];
  // drawn is sorted most liquid first; walk groups of equal liquidity.
  let i = 0;
  while (i < n) {
    let j = i;
    while (j + 1 < n && compareDecimalText(drawn[j + 1].liq, drawn[i].liq) === 0) j++;
    const missing = compareDecimalText(drawn[i].liq, null) >= 0;
    const rank = (i + j) / 2; // 0 = most liquid
    const p = n > 1 ? 1 - rank / (n - 1) : 1;
    const abs = (radiusFromLiquidity(drawn[i].liq) - MIN_RADIUS) / (MAX_RADIUS - MIN_RADIUS);
    const mix = n > 1 ? 0.75 * p + 0.25 * abs : abs;
    for (let k = i; k <= j; k++) out.push(missing ? MIN_RADIUS : MIN_RADIUS + (ceiling - MIN_RADIUS) * Math.min(1, mix));
    i = j + 1;
  }
  return out;
}

export function layoutNodes(assets: ReadonlyMap<string, Entry>, size: MapSize): Layout {
  const w = Math.max(1, size.width);
  const h = Math.max(1, size.height);
  const networks = new Set<string>();
  const rows: { key: string; network: string; liq: string | null }[] = [];
  for (const [key, e] of assets) {
    const n = e.msg.data.network;
    const network = typeof n === "string" ? n : "";
    networks.add(network);
    rows.push({ key, network, liq: liquidityOf(e) });
  }
  rows.sort((a, b) => byLiquidityDesc(a.liq, b.liq) || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  const names = [...networks].sort();
  const { radius, centers } = placeIslands(names, w, h);
  const islandOf = new Map<string, Island>();
  const islands: Island[] = names.map((network, i) => {
    const isl = { network, cx: centers[i].cx, cy: centers[i].cy, radius, count: 0 };
    islandOf.set(network, isl);
    return isl;
  });
  const drawn = rows.slice(0, MAX_NODES);
  const taken = new Map<string, Set<number>>();
  const placedBy = new Map<string, [number, number][]>();
  // Sizes are spread over the visible set: a node's rank by liquidity (ties
  // share their average rank) picks most of its radius, the absolute
  // magnitude the rest, so 20k-50k pools still differ. The ceiling shrinks
  // with node density so a crowded island stays readable.
  const radii = rankedRadii(drawn, islands);
  // Positions are probed in a FIXED order (key hash, then key), never by
  // liquidity rank, so a node does not jump when ranks change; only the radius
  // is rank-based. A node is pushed off its home slot only by nodes probed
  // before it.
  const order = drawn.map((_, i) => i).sort((i, j) => {
    const hi = slotHash(drawn[i].key);
    const hj = slotHash(drawn[j].key);
    return hi - hj || (drawn[i].key < drawn[j].key ? -1 : drawn[i].key > drawn[j].key ? 1 : 0);
  });
  const offsets: [number, number][] = new Array(drawn.length);
  for (const idx of order) {
    const row = drawn[idx];
    const isl = islandOf.get(row.network) as Island;
    isl.count += 1;
    let used = taken.get(row.network);
    if (!used) {
      used = new Set();
      taken.set(row.network, used);
    }
    let placed = placedBy.get(row.network);
    if (!placed) {
      placed = [];
      placedBy.set(row.network, placed);
    }
    // Probe the key's own slot, then a few far-apart slots, for one that is
    // free and not crowding an already placed node; if none (dense island)
    // take the first free slot after the key's own.
    const home = slotHash(row.key) % SLOTS;
    const sep = SEPARATION * isl.radius;
    let slot = -1;
    for (let k = 0; k < PROBES; k++) {
      const cand = (home + k * STRIDE) % SLOTS;
      if (used.has(cand)) continue;
      const [px, py] = slotPoint(cand, isl.radius);
      if (placed.every(([qx, qy]) => Math.hypot(px - qx, py - qy) >= sep)) {
        slot = cand;
        break;
      }
    }
    if (slot < 0) {
      slot = home;
      while (used.has(slot)) slot = (slot + 1) % SLOTS; // at most MAX_NODES < SLOTS keys
    }
    used.add(slot);
    const off = slotPoint(slot, isl.radius);
    placed.push(off);
    offsets[idx] = off;
  }
  const nodes: LayoutNode[] = drawn.map((row, idx) => {
    const isl = islandOf.get(row.network) as Island;
    return { key: row.key, network: row.network, x: isl.cx + offsets[idx][0], y: isl.cy + offsets[idx][1], r: radii[idx] };
  });
  return { nodes, islands, hidden: rows.length - drawn.length };
}

function signature(e: Entry): string {
  const n = e.msg.data.network;
  const l = e.msg.data.liquidity_usd;
  return (typeof n === "string" ? n : "") + "\u001f" + (typeof l === "string" ? l : "");
}

// Memoises a layout on what it depends on: per asset (key, network, liquidity
// text) plus the canvas size. A tick that only changes price (new Map, new
// entries) returns the same Layout object.
export function createLayoutMemo(compute: (assets: ReadonlyMap<string, Entry>, size: MapSize) => Layout = layoutNodes) {
  let sig: Map<string, string> | null = null;
  let last: Layout | null = null;
  let w = -1;
  let h = -1;
  return (assets: ReadonlyMap<string, Entry>, size: MapSize): Layout => {
    if (last && sig && w === size.width && h === size.height && sig.size === assets.size) {
      let same = true;
      for (const [k, e] of assets) {
        if (sig.get(k) !== signature(e)) {
          same = false;
          break;
        }
      }
      if (same) return last;
    }
    const next = new Map<string, string>();
    for (const [k, e] of assets) next.set(k, signature(e));
    sig = next;
    w = size.width;
    h = size.height;
    last = compute(assets, size);
    return last;
  };
}
