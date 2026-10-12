import { describe, expect, it } from "vitest";
import { applyFrame, initialState, type FeedState } from "../store";
import { assetKey } from "../store";
import { createLayoutMemo, layoutNodes, MAX_NODES, MAX_RADIUS, MIN_RADIUS, radiusFromLiquidity, slotHash } from "./layout";

const NOW = Date.parse("2026-10-12T10:00:00Z");
export const tick = (network: string, pool: string, liq: string | null = "1000", ts = "2026-10-12T09:59:50Z") => ({
  kind: "asset_tick", ts, source: "demo", mode: "demo",
  data: { network, pool_address: pool, name: `${pool} / SOL`, price_usd: "0.5", liquidity_usd: liq, fdv_usd: "5", source: "gt" },
});
const build = (msgs: unknown[], base: FeedState = initialState()) =>
  applyFrame(base, { type: "delta", mode: "demo", messages: msgs } as never, NOW);
const SIZE = { width: 900, height: 500 };

function many(n: number, networks = ["solana", "base", "eth"]) {
  const out = [];
  for (let i = 0; i < n; i++) out.push(tick(networks[i % networks.length], `pool-${i}`, String(1000 + ((i * 7919) % 90000))));
  return out;
}

describe("radiusFromLiquidity", () => {
  it("is bounded and monotonic, null at the minimum", () => {
    expect(radiusFromLiquidity(null)).toBe(MIN_RADIUS);
    expect(radiusFromLiquidity("abc")).toBe(MIN_RADIUS);
    expect(radiusFromLiquidity("0")).toBe(MIN_RADIUS);
    expect(radiusFromLiquidity("1E+30")).toBe(MAX_RADIUS);
    let prev = 0;
    for (const t of ["1", "1000", "5000", "20000", "1E+5", "3500000", "1E+7", "1E+9"]) {
      const r = radiusFromLiquidity(t);
      expect(r).toBeGreaterThanOrEqual(prev);
      expect(r).toBeGreaterThanOrEqual(MIN_RADIUS);
      expect(r).toBeLessThanOrEqual(MAX_RADIUS);
      prev = r;
    }
    expect(MIN_RADIUS).toBe(3);
    expect(MAX_RADIUS).toBe(22);
    expect(radiusFromLiquidity("0.00001")).toBe(MIN_RADIUS);
    expect(radiusFromLiquidity("1e99999")).toBe(MAX_RADIUS);
    expect(radiusFromLiquidity("1e-99999")).toBe(MIN_RADIUS);
    expect(radiusFromLiquidity("1E+5")).toBe(radiusFromLiquidity("100000"));
  });
});

describe("layoutNodes", () => {
  it("places the same asset at the same position between calls", () => {
    const st = build(many(40));
    const a = layoutNodes(st.assets, SIZE);
    const b = layoutNodes(build(many(40)).assets, SIZE);
    expect(a.nodes.map((n) => [n.key, n.x, n.y, n.r])).toEqual(b.nodes.map((n) => [n.key, n.x, n.y, n.r]));
  });

  it("keeps each node inside its island and islands apart", () => {
    const lay = layoutNodes(build(many(120, ["solana", "base", "eth", "bsc", "arb"])).assets, SIZE);
    expect(lay.islands).toHaveLength(5);
    for (const n of lay.nodes) {
      const isl = lay.islands.find((i) => i.network === n.network)!;
      expect(Math.hypot(n.x - isl.cx, n.y - isl.cy)).toBeLessThanOrEqual(isl.radius);
    }
    for (const i of lay.islands) {
      expect(i.cx - i.radius).toBeGreaterThanOrEqual(0);
      expect(i.cx + i.radius).toBeLessThanOrEqual(SIZE.width);
      expect(i.cy - i.radius).toBeGreaterThanOrEqual(0);
      expect(i.cy + i.radius).toBeLessThanOrEqual(SIZE.height);
      for (const j of lay.islands) {
        if (i !== j) expect(Math.hypot(i.cx - j.cx, i.cy - j.cy)).toBeGreaterThan(i.radius + j.radius);
      }
    }
  });

  it("works for one island and for none", () => {
    expect(layoutNodes(new Map(), SIZE)).toMatchObject({ nodes: [], islands: [], hidden: 0 });
    const lay = layoutNodes(build([tick("solana", "a")]).assets, SIZE);
    expect(lay.islands).toHaveLength(1);
    expect(lay.islands[0].radius).toBeGreaterThan(50);
  });

  it("does not move a node when liquidity ranks change (positions ignore rank)", () => {
    const a = layoutNodes(build(many(80)).assets, SIZE);
    const shuffled = many(80).map((m, i) => ({ ...m, data: { ...m.data, liquidity_usd: String(1000 + ((i * 104729) % 90001)) } }));
    const b = layoutNodes(build(shuffled).assets, SIZE);
    const pos = (l: typeof a) => new Map(l.nodes.map((n) => [n.key, [n.x, n.y]]));
    expect(pos(b)).toEqual(pos(a));
    expect(b.nodes.map((n) => n.r)).not.toEqual(a.nodes.map((n) => n.r)); // radius stays rank-based
  });

  it("when a pool is added, only nodes probed after it in the fixed order can move", () => {
    const before = layoutNodes(build(many(60)).assets, SIZE);
    const extra = tick("solana", "pool-new", "999999");
    const after = layoutNodes(build([...many(60), extra]).assets, SIZE);
    const order = (k: string) => [slotHash(k), k] as const;
    const newKey = assetKey(extra.data)!;
    const [nh, nk] = order(newKey);
    const a = new Map(after.nodes.map((m) => [m.key, [m.x, m.y]]));
    for (const m of before.nodes) {
      const p = a.get(m.key)!;
      if (p[0] === m.x && p[1] === m.y) continue;
      const [h, k] = order(m.key);
      expect(h > nh || (h === nh && k > nk)).toBe(true);
    }
  });

  it("moves almost nobody when a pool is added (only collided or crowded, lower-ranked nodes)", () => {
    const moved = (n: number, networks: string[]) => {
      const before = layoutNodes(build(many(n, networks)).assets, SIZE);
      const after = layoutNodes(build(many(n + 1, networks)).assets, SIZE);
      const a = new Map(after.nodes.map((m) => [m.key, [m.x, m.y]]));
      return before.nodes.filter((m) => a.get(m.key)![0] !== m.x || a.get(m.key)![1] !== m.y).length / n;
    };
    expect(moved(12, ["solana"])).toBeLessThanOrEqual(0.2);
    expect(moved(60, ["solana", "base", "eth"])).toBeLessThanOrEqual(0.3);
  });

  it("draws the 300 most liquid and counts the rest", () => {
    const st = build(many(350));
    const lay = layoutNodes(st.assets, SIZE);
    expect(MAX_NODES).toBe(300);
    expect(lay.nodes).toHaveLength(300);
    expect(lay.hidden).toBe(50);
    // sorted by liquidity descending: the first is the most liquid of all
    const liq = (k: string) => st.assets.get(k)!.msg.data.liquidity_usd as string;
    const all = [...st.assets.keys()].map(liq).map((t) => t.padStart(8, "0")).sort().reverse();
    expect(liq(lay.nodes[0].key).padStart(8, "0")).toBe(all[0]);
    const drawn = new Set(lay.nodes.map((n) => n.key));
    const worstDrawn = liq(lay.nodes[299].key).padStart(8, "0");
    for (const [k] of st.assets) if (!drawn.has(k)) expect(liq(k).padStart(8, "0") <= worstDrawn).toBe(true);
  });

  it("uses assetKey as node key and puts missing liquidity last at the minimum radius", () => {
    const st = build([tick("solana", "a", null), tick("solana", "b", "50000")]);
    const lay = layoutNodes(st.assets, SIZE);
    expect(lay.nodes.map((n) => n.key)).toEqual([
      assetKey({ network: "solana", pool_address: "b" }),
      assetKey({ network: "solana", pool_address: "a" }),
    ]);
    expect(lay.nodes[1].r).toBe(MIN_RADIUS);
  });

  it("gives 300 keys of one island 300 distinct positions (collision probing)", () => {
    const st = build(many(300, ["solana"]));
    const lay = layoutNodes(st.assets, SIZE);
    expect(new Set(lay.nodes.map((n) => `${n.x},${n.y}`)).size).toBe(300);
    // forced collisions: with many keys in a tiny slot space two must have collided
    const dense = layoutNodes(build(many(300, ["solana"])).assets, SIZE);
    expect(dense.nodes).toHaveLength(300);
  });

  it("is cheap for 300 nodes", () => {
    const st = build(many(300));
    layoutNodes(st.assets, SIZE);
    const times: number[] = [];
    for (let i = 0; i < 9; i++) {
      const t0 = performance.now();
      layoutNodes(st.assets, SIZE);
      times.push(performance.now() - t0);
    }
    times.sort((a, b) => a - b);
    const ms = times[4]; // median: one slow run under load does not fail the test
    console.log(`layoutNodes(300) median: ${ms.toFixed(3)} ms`);
    expect(ms).toBeLessThan(100);
  });
});

describe("layout fills the stage", () => {
  const syn = Array.from({ length: 12 }, (_, i) =>
    tick("synthetic", `SYN-${String(i).padStart(2, "0")}`, String(20000 + i * 2700)));

  it("scales one island to the stage and spreads similar keys over the whole disc", () => {
    const lay = layoutNodes(build(syn).assets, { width: 1000, height: 500 });
    const isl = lay.islands[0];
    expect(isl.radius).toBeCloseTo(250 - 26, 0);
    const rel = lay.nodes.map((n) => Math.hypot(n.x - isl.cx, n.y - isl.cy) / isl.radius);
    expect(Math.max(...rel)).toBeGreaterThan(0.7);
    expect(Math.min(...rel)).toBeLessThan(0.45);
    const quadrants = new Set(lay.nodes.map((n) => `${n.x >= isl.cx}${n.y >= isl.cy}`));
    expect(quadrants.size).toBe(4);
  });

  it("keeps a sparse island's nodes from crowding each other", () => {
    const lay = layoutNodes(build(syn).assets, { width: 1000, height: 500 });
    const R = lay.islands[0].radius;
    let min = Infinity;
    for (let i = 0; i < lay.nodes.length; i++)
      for (let j = i + 1; j < lay.nodes.length; j++)
        min = Math.min(min, Math.hypot(lay.nodes[i].x - lay.nodes[j].x, lay.nodes[i].y - lay.nodes[j].y));
    expect(min).toBeGreaterThanOrEqual(0.17 * R * 0.99);
  });

  it("makes close liquidities visibly different in size, within the clamp", () => {
    const lay = layoutNodes(build(syn).assets, { width: 1000, height: 500 });
    const rs = lay.nodes.map((n) => n.r);
    expect(Math.max(...rs) - Math.min(...rs)).toBeGreaterThanOrEqual(8);
    for (const r of rs) {
      expect(r).toBeGreaterThanOrEqual(MIN_RADIUS);
      expect(r).toBeLessThanOrEqual(MAX_RADIUS);
    }
    // more liquid is never smaller
    for (let i = 1; i < rs.length; i++) expect(rs[i]).toBeLessThanOrEqual(rs[i - 1]);
  });

  it("keeps dense islands from drowning in big nodes", () => {
    const lay = layoutNodes(build(many(300, ["solana"])).assets, { width: 1000, height: 500 });
    expect(Math.max(...lay.nodes.map((n) => n.r))).toBeLessThan(MAX_RADIUS);
  });
});

describe("createLayoutMemo", () => {
  it("recomputes only when key, liquidity text, network or size change", () => {
    let calls = 0;
    const memo = createLayoutMemo((a, s) => {
      calls += 1;
      return layoutNodes(a, s);
    });
    const st = build(many(10));
    const a = memo(st.assets, SIZE);
    // a price-only change: new Map and new entries, same signature
    const moved = build(many(10).map((m) => ({ ...m, ts: "2026-10-12T10:00:00Z", data: { ...m.data, price_usd: "9" } })));
    expect(memo(moved.assets, SIZE)).toBe(a);
    expect(calls).toBe(1);
    memo(moved.assets, { width: 901, height: 500 });
    expect(calls).toBe(2);
    memo(build([...many(10), tick("solana", "new")]).assets, { width: 901, height: 500 });
    expect(calls).toBe(3);
    const liq = many(10).map((m, i) => (i === 0 ? { ...m, data: { ...m.data, liquidity_usd: "77777" } } : m));
    memo(build(liq).assets, { width: 901, height: 500 });
    expect(calls).toBe(4);
  });
});
