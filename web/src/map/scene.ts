// Pure scene model of the asset map: turns feed state + layout + clocks into
// drawable items. No canvas, no React, no clock reads.
// Two clocks on purpose: `now` is wall time (epoch ms) and only measures data
// age through messageAge; `opts.clock` is the animation clock (performance.now
// style) used by flashes and the intro.

import { compareDecimalText, displayName } from "../format";
import { messageAge, NO_REASON, STALE_AFTER_MS } from "../derive";
import type { Entry, FeedState } from "../store";
import type { Layout } from "./layout";

export const FLASH_MS = 600;
export const REJECTION_WINDOW_MS = 30_000;
export const INTRO_DELAY_MS = 300; // stagger spread over the nodes
export const INTRO_GROW_MS = 400; // growth of each node
export const INTRO_TOTAL_MS = INTRO_DELAY_MS + INTRO_GROW_MS + 20;
export const ALPHA_FLOOR = 0.35;
const MIN_HIT = 9; // minimum hit radius in px so small nodes are clickable

export type SceneStatus = "watching" | "position" | "rejected" | "stale";

export interface SceneItem {
  key: string;
  network: string;
  x: number;
  y: number;
  r: number;
  alpha: number; // 0..1 from data age
  status: SceneStatus; // primary status: rejected > position > stale > watching
  flash: number; // 0..1, 1 right after a new price
  label: string;
  position: boolean;
  rejection: string | null; // reason_code verbatim
  stale: boolean;
}

export interface SceneOptions {
  clock: number;
  reducedMotion: boolean;
  introStart: number | null;
}

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

// Matching rule: an asset's pool_address is its market. A position or a
// decision belongs to an asset when its market_id (or, for positions,
// token_id) equals that pool_address. The synthetic demo uses the pool name
// (SYN-xx) for all three. Position is "open" while quantity is a valid
// decimal > 0; an unparseable or absent quantity counts as open (never hide a
// position because of a bad value).
// Shared with the 3D stage inference (scene3d/stages.ts).
export function isOpenPosition(d: Record<string, unknown>): boolean {
  const q = str(d.quantity);
  return !(q !== null && compareDecimalText(q, null) < 0 && compareDecimalText(q, "0") <= 0);
}

export function openPositionIds(positions: Iterable<Entry>): Set<string> {
  const ids = new Set<string>();
  for (const e of positions) {
    const d = e.msg.data;
    if (!isOpenPosition(d)) continue;
    const m = str(d.market_id);
    const t = str(d.token_id);
    if (m !== null) ids.add(m);
    if (t !== null) ids.add(t);
  }
  return ids;
}

// Latest rejection per market_id inside the window (by message ts, ties by arrival).
function recentRejections(state: FeedState, now: number): Map<string, string> {
  const best = new Map<string, Entry>();
  for (const e of state.decisions.values()) {
    const d = e.msg.data;
    if (d.allowed !== false) continue;
    const market = str(d.market_id);
    if (market === null) continue;
    const age = now - e.ts;
    if (age > REJECTION_WINDOW_MS) continue;
    const cur = best.get(market);
    if (!cur || e.ts > cur.ts || (e.ts === cur.ts && e.seq > cur.seq)) best.set(market, e);
  }
  const out = new Map<string, string>();
  for (const [market, e] of best) out.set(market, str(e.msg.data.reason_code) ?? NO_REASON);
  return out;
}

export function sceneModel(
  state: FeedState,
  layout: Layout,
  now: number,
  flashes: ReadonlyMap<string, number>,
  opts: SceneOptions,
): SceneItem[] {
  const open = openPositionIds(state.positions.values());
  const rejections = recentRejections(state, now);
  const n = layout.nodes.length;
  const intro = opts.introStart !== null && !opts.reducedMotion;
  const items: SceneItem[] = new Array(n);
  for (let i = 0; i < n; i++) {
    const node = layout.nodes[i];
    const entry = state.assets.get(node.key) as Entry;
    const d = entry.msg.data;
    const pool = str(d.pool_address);
    const age = messageAge(entry.msg, now);
    const stale = age === null || age > STALE_AFTER_MS; // same boundary as derive.ts and the table
    let alpha = age === null ? ALPHA_FLOOR : 1 - (1 - ALPHA_FLOOR) * Math.min(1, Math.max(0, age / STALE_AFTER_MS));
    const start = flashes.get(node.key);
    const sinceFlash = start === undefined ? Infinity : opts.clock - start;
    const recent = sinceFlash >= 0 && sinceFlash < FLASH_MS;
    let flash = 0;
    if (recent) {
      if (opts.reducedMotion) alpha = 1;
      else flash = 1 - sinceFlash / FLASH_MS;
    }
    let r = node.r;
    if (intro) {
      const delay = n > 1 ? (INTRO_DELAY_MS * i) / (n - 1) : 0;
      const p = Math.min(1, Math.max(0, (opts.clock - (opts.introStart as number) - delay) / INTRO_GROW_MS));
      r = node.r * (1 - (1 - p) * (1 - p) * (1 - p));
    }
    const position = pool !== null && open.has(pool);
    const rejection = pool !== null ? (rejections.get(pool) ?? null) : null;
    items[i] = {
      key: node.key,
      network: node.network,
      x: node.x,
      y: node.y,
      r,
      alpha,
      status: rejection !== null ? "rejected" : position ? "position" : stale ? "stale" : "watching",
      flash,
      label: displayName(str(d.name) ?? pool ?? "—"),
      position,
      rejection,
      stale,
    };
  }
  return items;
}

// Node under the pointer: a linear scan over at most 300 items, run from the
// animation loop only, never per mouse event. Among overlapping hits the
// topmost wins: the smallest radius (small nodes are drawn on top of big
// ones), then the nearest centre.
export function hitTest(items: readonly SceneItem[], x: number, y: number): string | null {
  let bestKey: string | null = null;
  let bestR = Infinity;
  let bestD = Infinity;
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    const reach = Math.max(it.r, MIN_HIT);
    const dx = x - it.x;
    const dy = y - it.y;
    const dist = Math.sqrt(dx * dx + dy * dy);
    if (dist > reach) continue;
    if (it.r < bestR || (it.r === bestR && dist < bestD)) {
      bestR = it.r;
      bestD = dist;
      bestKey = it.key;
    }
  }
  return bestKey;
}

// Tooltip corner: right and below the pointer, flipped left/up near the
// right/bottom edge, and never outside the stage.
export function tooltipPosition(px: number, py: number, stageW: number, stageH: number, tipW = 240, tipH = 130): { x: number; y: number } {
  const OFFSET = 14;
  let x = px + OFFSET;
  if (x + tipW > stageW) x = px - OFFSET - tipW;
  let y = py + OFFSET;
  if (y + tipH > stageH) y = py - OFFSET - tipH;
  return { x: Math.max(0, Math.min(x, stageW - tipW)), y: Math.max(0, Math.min(y, stageH - tipH)) };
}
