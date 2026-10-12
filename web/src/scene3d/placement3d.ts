// Pure target placement of the 3D pipeline scene (no WebGL, no clock, no
// Math.random) plus framerate-independent damped motion towards the targets.
//
// World layout: stages are columns along +X (index * columnGap, centred on 0),
// networks are lanes along Z (sorted by name; the lanes evenly divide the
// plane depth, so a single network spans all of it),
// Y in [0, height] comes from the chosen metric. A node's X/Z do NOT depend on
// liquidity rank or arrival order: nodes of one (stage, network) cell are
// probed in a FIXED order (key hash, then key), each taking the grid slot its
// key hashes to or the next acceptable probe. Adding a node therefore only
// moves nodes probed after it that collide with it. Y and radius are
// rank-based and may change when liquidity changes.
//
// Y conventions (all by text comparison / rank, never Number() on money):
//  - liquidity: rank of liquidity_usd over the visible set, in (0, 1] x height;
//    ties share a value; missing/invalid liquidity -> y = 0.
//  - relativePrice: same, rank of price_usd within the node's OWN network, so
//    networks are comparable; missing/invalid price -> y = 0.
//  - age: by message ts, newest lowest (y = 0), oldest highest; ties share;
//    a non-finite ts counts as the oldest. `now` is accepted for API symmetry
//    and does not affect the ordering.
// A node with no StageInfo is placed in "sources" and counts as stale.

import { compareDecimalText } from "../format";
import { MAX_NODES, MAX_RADIUS, MIN_RADIUS, byLiquidityDesc, rankedRadii, slotHash, type Island } from "../map/layout";
import type { Entry } from "../store";
import { STAGES, type StageInfo } from "./stages";

export type Metric = "liquidity" | "relativePrice" | "age";

export interface PlaceOptions {
  metric: Metric;
  now: number;
  columnGap?: number;
  laneGap?: number;
  height?: number;
  maxNodes?: number;
}

export interface Node3D {
  key: string;
  stage: StageInfo["stage"];
  x: number;
  y: number;
  z: number;
  radius: number; // world units
  stale: boolean;
  rejected: boolean;
}

export interface Pos3 {
  x: number;
  y: number;
  z: number;
}

export const DEFAULT_COLUMN_GAP = 10;
export const DEFAULT_LANE_GAP = 8;
export const DEFAULT_HEIGHT = 10;
export const RADIUS_SCALE = 0.075; // world units per drawing pixel of the 2D map
export const MAX_WORLD_RADIUS = 1.2; // the biggest nodes grow less than the small ones
export const MAX_DELTA = 0.1; // seconds
export const DAMP_LAMBDA = 6;

const GRID = 128; // candidate slots per axis inside a cell
const USABLE = 0.8; // fraction of a column gap / lane span a cell's nodes may spread over
const MIN_SEP = 0.45; // preferred distance in world units between two nodes of a cell (blue-noise dart throwing)
const PROBES = 40;
const SLOTS = GRID * GRID;
// Density scaling of the WORLD radius: a lane span of one laneGap holding n
// nodes gets radius x clamp(sqrt(DENSE_REF / n), DENSE_MIN, 1), so a dense
// cell (250 nodes in a one-network plane) draws small distinguishable dots
// while a sparse one keeps the full rank-based sizes. Relative sizes inside
// a cell are untouched (same factor for all its nodes).
export const DENSE_REF = 12;
export const DENSE_MIN = 0.35;
const RADIUS_BASIS = 300; // island radius handed to the shared radius ranking

const cmp = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);

function text(v: unknown): string | null {
  return typeof v === "string" ? v : null;
}

// Value in (0, 1] by rank among the valid values of a group (ties share the
// value); invalid or missing values give 0.
function rankValues(values: ReadonlyArray<string | null>): number[] {
  const valid: number[] = [];
  values.forEach((v, i) => {
    if (v !== null && compareDecimalText(v, null) < 0) valid.push(i);
  });
  valid.sort((a, b) => compareDecimalText(values[a], values[b]) || a - b);
  const out: number[] = new Array(values.length).fill(0);
  let i = 0;
  while (i < valid.length) {
    let j = i;
    while (j + 1 < valid.length && compareDecimalText(values[valid[j + 1]], values[valid[i]]) === 0) j++;
    for (let k = i; k <= j; k++) out[valid[k]] = (j + 1) / valid.length;
    i = j + 1;
  }
  return out;
}

// 0 for the newest, 1 for the oldest; ties share; one distinct ts gives 0.
function ageValues(ts: ReadonlyArray<number>): number[] {
  const fin = (i: number): boolean => Number.isFinite(ts[i]);
  const order = ts.map((_, i) => i).sort((a, b) => (fin(a) && fin(b) ? ts[b] - ts[a] : fin(a) ? -1 : fin(b) ? 1 : 0) || a - b);
  const same = (a: number, b: number): boolean => ts[a] === ts[b] || (!fin(a) && !fin(b));
  const groups: number[][] = [];
  for (const idx of order) {
    const last = groups[groups.length - 1];
    if (last && same(last[0], idx)) last.push(idx);
    else groups.push([idx]);
  }
  const out: number[] = new Array(ts.length).fill(0);
  groups.forEach((g, gi) => {
    for (const idx of g) out[idx] = groups.length > 1 ? gi / (groups.length - 1) : 0;
  });
  return out;
}

export function placeNodes(
  assets: ReadonlyMap<string, Entry>,
  stages: ReadonlyMap<string, StageInfo>,
  options: PlaceOptions,
): { nodes: Node3D[]; hidden: number } {
  const columnGap = options.columnGap ?? DEFAULT_COLUMN_GAP;
  const laneGap = options.laneGap ?? DEFAULT_LANE_GAP;
  const height = options.height ?? DEFAULT_HEIGHT;
  const maxNodes = Math.max(0, Math.floor(options.maxNodes ?? MAX_NODES));

  interface Row {
    key: string;
    entry: Entry;
    network: string;
    liq: string | null;
    price: string | null;
  }
  const rows: Row[] = [];
  for (const [key, entry] of assets) {
    rows.push({ key, entry, network: text(entry.msg.data.network) ?? "", liq: text(entry.msg.data.liquidity_usd), price: text(entry.msg.data.price_usd) });
  }
  rows.sort((a, b) => byLiquidityDesc(a.liq, b.liq) || cmp(a.key, b.key));
  const drawn = rows.slice(0, maxNodes);
  const hidden = rows.length - drawn.length;

  const networks = [...new Set(drawn.map((r) => r.network))].sort(cmp);
  // Lanes evenly divide the plane depth (at least two lanes of it, as in
  // sceneExtents): one network owns the whole depth, several get laneGap each.
  const depth = Math.max(2, networks.length) * laneGap;
  const laneSpan = depth / Math.max(1, networks.length);
  const laneOf = new Map(networks.map((n, i) => [n, (i - (networks.length - 1) / 2) * laneSpan]));

  // Radius: the 2D map's ranking, scaled to world units.
  const islands: Island[] = networks.map((network) => ({ network, cx: 0, cy: 0, radius: RADIUS_BASIS, count: 0 }));
  const radii = rankedRadii(drawn.map((r) => ({ liq: r.liq, network: r.network })), islands);

  // Y values in [0, 1].
  let t: number[];
  if (options.metric === "liquidity") t = rankValues(drawn.map((r) => r.liq));
  else if (options.metric === "age") t = ageValues(drawn.map((r) => r.entry.ts));
  else {
    t = new Array(drawn.length).fill(0);
    for (const net of networks) {
      const idx = drawn.map((_, i) => i).filter((i) => drawn[i].network === net);
      const vals = rankValues(idx.map((i) => drawn[i].price));
      idx.forEach((i, k) => (t[i] = vals[k]));
    }
  }

  // X/Z: per (stage, network) cell, probed in fixed key-hash order.
  const stageOf = drawn.map((r) => stages.get(r.key));
  const stageName = (i: number): StageInfo["stage"] => stageOf[i]?.stage ?? "sources";
  const colOf = (stage: string): number => {
    const i = (STAGES as readonly string[]).indexOf(stage);
    return ((i < 0 ? 0 : i) - (STAGES.length - 1) / 2) * columnGap;
  };
  const order = drawn.map((_, i) => i).sort((a, b) => slotHash(drawn[a].key) - slotHash(drawn[b].key) || cmp(drawn[a].key, drawn[b].key));
  const cellW = columnGap * USABLE;
  const cellD = laneSpan * USABLE;
  const offX = (slot: number): number => (((slot % GRID) + 0.5) / GRID - 0.5) * cellW;
  const offZ = (slot: number): number => ((Math.floor(slot / GRID) + 0.5) / GRID - 0.5) * cellD;
  const used = new Map<string, Set<number>>();
  // Placed offsets per cell, bucketed by MIN_SEP so a clearance check only
  // looks at the 3 x 3 neighbouring buckets.
  const placed = new Map<string, Map<number, number[]>>();
  const bucket = (v: number): number => Math.floor(v / MIN_SEP) + 1000;
  const slotOf: number[] = new Array(drawn.length);
  const cellCount = new Map<string, number>();
  for (const idx of order) {
    const cell = stageName(idx) + "\u001f" + drawn[idx].network;
    cellCount.set(cell, (cellCount.get(cell) ?? 0) + 1);
    let u = used.get(cell);
    let p = placed.get(cell);
    if (!u || !p) {
      used.set(cell, (u = new Set()));
      placed.set(cell, (p = new Map()));
    }
    // Candidates: the key's home slot, then slots hashed from key + probe
    // number. The first one at least MIN_SEP from every node placed so far
    // wins; otherwise the candidate with the largest clearance (ties: first).
    const key = drawn[idx].key;
    let slot = -1;
    let best = -1;
    let bestClear = -1;
    for (let k = 0; k < PROBES; k++) {
      const cand = (k === 0 ? slotHash(key) : slotHash(key + "\u001f" + k)) % SLOTS;
      if (u.has(cand)) continue;
      const cx = offX(cand);
      const cz = offZ(cand);
      let clear = Infinity;
      const bx = bucket(cx);
      const bz = bucket(cz);
      for (let dx = -1; dx <= 1; dx++)
        for (let dz = -1; dz <= 1; dz++) {
          const pts = p.get((bx + dx) * 4096 + bz + dz);
          if (!pts) continue;
          for (let q = 0; q < pts.length; q += 2) {
            const d = Math.hypot(cx - pts[q], cz - pts[q + 1]);
            if (d < clear) clear = d;
          }
        }
      if (clear >= MIN_SEP) {
        slot = cand;
        break;
      }
      if (clear > bestClear) {
        bestClear = clear;
        best = cand;
      }
    }
    if (slot < 0) slot = best;
    if (slot < 0) {
      slot = slotHash(key) % SLOTS;
      while (u.has(slot)) slot = (slot + 1) % SLOTS; // cells hold at most SLOTS nodes
    }
    u.add(slot);
    const px = offX(slot);
    const pz = offZ(slot);
    const bk = bucket(px) * 4096 + bucket(pz);
    const list = p.get(bk);
    if (list) list.push(px, pz);
    else p.set(bk, [px, pz]);
    slotOf[idx] = slot;
  }

  const nodes: Node3D[] = drawn.map((r, i) => {
    const slot = slotOf[i];
    const n = cellCount.get(stageName(i) + "\u001f" + r.network) ?? 1;
    const density = Math.min(1, Math.max(DENSE_MIN, Math.sqrt(DENSE_REF / Math.max(1, n / (laneSpan / laneGap)))));
    return {
      key: r.key,
      stage: stageName(i),
      x: colOf(stageName(i)) + offX(slot),
      y: t[i] * height,
      z: (laneOf.get(r.network) ?? 0) + offZ(slot),
      radius: Math.min(MAX_WORLD_RADIUS, Math.min(MAX_RADIUS, Math.max(MIN_RADIUS, radii[i])) * RADIUS_SCALE) * density,
      stale: stageOf[i]?.stale ?? true,
      rejected: stageOf[i]?.rejected ?? false,
    };
  });
  return { nodes, hidden };
}

// Exponential approach, independent of the frame rate; never overshoots.
export function damp(current: number, target: number, lambda: number, delta: number): number {
  if (!(delta > 0) || !(lambda > 0) || !Number.isFinite(target)) return current;
  return current + (target - current) * (1 - Math.exp(-lambda * delta));
}

// New positions one step towards the targets. New keys start at their target,
// removed keys are dropped; reducedMotion jumps to the targets. delta is
// clamped to MAX_DELTA so a tab coming back from hidden does not teleport.
export function stepNodes(
  current: ReadonlyMap<string, Pos3>,
  targets: readonly Node3D[],
  delta: number,
  reducedMotion: boolean,
): Map<string, Pos3> {
  const dt = Math.min(delta > 0 ? delta : 0, MAX_DELTA);
  const out = new Map<string, Pos3>();
  for (const n of targets) {
    const cur = current.get(n.key);
    if (reducedMotion || !cur) out.set(n.key, { x: n.x, y: n.y, z: n.z });
    else out.set(n.key, { x: damp(cur.x, n.x, DAMP_LAMBDA, dt), y: damp(cur.y, n.y, DAMP_LAMBDA, dt), z: damp(cur.z, n.z, DAMP_LAMBDA, dt) });
  }
  return out;
}

export const MOVE_EPSILON = 1e-3; // world units: closer than this counts as arrived

// In-place variant of stepNodes for the render loop: `positions` and `targets`
// are packed xyz triples, `count` nodes are stepped, nothing is allocated and
// the exp factor is computed once per call. Same rules as stepNodes (delta
// clamped to MAX_DELTA, reducedMotion jumps to the targets) plus: a non-finite
// target leaves the node where it is, a non-finite current position snaps to a
// finite target, and a node within MOVE_EPSILON of its target snaps onto it so
// the animation ends. Returns true while any node is still further than
// MOVE_EPSILON from its target.
export function stepInto(positions: Float32Array, targets: Float32Array, count: number, delta: number, reducedMotion: boolean): boolean {
  const n = Math.min(Math.max(0, Math.floor(count) || 0), positions.length / 3 | 0, targets.length / 3 | 0);
  const dt = Math.min(delta > 0 ? delta : 0, MAX_DELTA);
  const factor = reducedMotion ? 1 : dt > 0 ? 1 - Math.exp(-DAMP_LAMBDA * dt) : 0;
  let moving = false;
  for (let i = 0; i < n * 3; i++) {
    const t = targets[i];
    if (!Number.isFinite(t)) continue;
    const c = positions[i];
    if (reducedMotion || !Number.isFinite(c)) {
      positions[i] = t;
      continue;
    }
    let v = c + (t - c) * factor;
    if (Math.abs(t - v) <= MOVE_EPSILON) v = t;
    else moving = true;
    positions[i] = v;
  }
  return moving;
}

// Column X positions and scene extents for `networkCount` lanes, from the same
// defaults placeNodes uses (so the camera bounds and the floor grid match the
// nodes). At least two lanes of depth keep a one-network scene from being a strip.
export function sceneExtents(
  networkCount: number,
  options: { columnGap?: number; laneGap?: number; height?: number } = {},
): { columnX: number[]; extents: { width: number; depth: number; height: number } } {
  const columnGap = options.columnGap ?? DEFAULT_COLUMN_GAP;
  const laneGap = options.laneGap ?? DEFAULT_LANE_GAP;
  const height = options.height ?? DEFAULT_HEIGHT;
  const lanes = Number.isFinite(networkCount) ? Math.max(2, Math.floor(networkCount)) : 2;
  const columnX = STAGES.map((_, i) => (i - (STAGES.length - 1) / 2) * columnGap);
  return { columnX, extents: { width: STAGES.length * columnGap, depth: lanes * laneGap, height } };
}

// Memoises placeNodes on what the placement depends on: per asset (key,
// network, liquidity text, stage, rejected/stale flags) plus the price text for
// "relativePrice" and the message ts for "age", and the metric/limits. A tick
// that only changes something else (e.g. the price under "liquidity") returns
// the same result object, so the consumers do not re-sync.
export function createPlacementMemo() {
  let sig = "";
  let last: { nodes: Node3D[]; hidden: number } | null = null;
  return (
    assets: ReadonlyMap<string, Entry>,
    stages: ReadonlyMap<string, StageInfo>,
    options: PlaceOptions,
  ): { nodes: Node3D[]; hidden: number } => {
    const parts: string[] = [options.metric, String(options.columnGap), String(options.laneGap), String(options.height), String(options.maxNodes)];
    for (const [key, e] of assets) {
      const d = e.msg.data;
      const st = stages.get(key);
      parts.push(
        key,
        text(d.network) ?? "",
        text(d.liquidity_usd) ?? "\u0000",
        st ? st.stage + (st.rejected ? "r" : "") + (st.stale ? "s" : "") : "-",
        options.metric === "relativePrice" ? (text(d.price_usd) ?? "\u0000") : "",
        options.metric === "age" ? String(e.ts) : "",
      );
    }
    const next = parts.join("\u001f");
    if (last && next === sig) return last;
    sig = next;
    last = placeNodes(assets, stages, options);
    return last;
  };
}
