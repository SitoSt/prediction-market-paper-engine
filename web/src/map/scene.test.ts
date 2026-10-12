import { describe, expect, it } from "vitest";
import { STALE_AFTER_MS } from "../derive";
import { applyFrame, assetKey, initialState, type FeedState } from "../store";
import { layoutNodes } from "./layout";
import { FLASH_MS, hitTest, tooltipPosition, REJECTION_WINDOW_MS, sceneModel, type SceneItem, type SceneOptions } from "./scene";

const NOW = Date.parse("2026-10-12T10:00:00Z");
const iso = (agoMs: number) => new Date(NOW - agoMs).toISOString();
const SIZE = { width: 900, height: 500 };
const asset = (pool: string, agoMs = 1000, liq = "1000", network = "synthetic") => ({
  kind: "asset_tick", ts: iso(agoMs), source: "demo", mode: "demo",
  data: { network, pool_address: pool, name: `${pool} / SOL`, price_usd: "0.5", liquidity_usd: liq, fdv_usd: "5", source: "x" },
});
const position = (market: string, qty = "10", token = market) => ({
  kind: "position", ts: iso(1000), source: "demo", mode: "demo",
  data: { run_id: "r", market_id: market, token_id: token, outcome: "YES", quantity: qty, cost_basis: "5", realized_pnl: "0" },
});
const decision = (market: string, allowed: boolean, agoMs: number, reason: string | null = "NET_EDGE_TOO_LOW", id = `${market}-${agoMs}`) => ({
  kind: "decision", ts: iso(agoMs), source: "demo", mode: "demo",
  data: { run_id: "r", intent_id: id, market_id: market, allowed, reason_code: reason },
});
const build = (msgs: unknown[], base: FeedState = initialState()) =>
  applyFrame(base, { type: "delta", mode: "demo", messages: msgs } as never, NOW);
const OPTS: SceneOptions = { clock: 10_000, reducedMotion: false, introStart: null };
const scene = (st: FeedState, flashes = new Map<string, number>(), opts = OPTS, now = NOW) =>
  sceneModel(st, layoutNodes(st.assets, SIZE), now, flashes, opts);
const keyOf = (pool: string) => assetKey({ network: "synthetic", pool_address: pool }) as string;
const item = (items: SceneItem[], pool: string) => items.find((i) => i.key === keyOf(pool)) as SceneItem;

describe("sceneModel", () => {
  it("watching, label and full alpha for fresh data", () => {
    const it0 = item(scene(build([asset("a", 500)])), "a");
    expect(it0.status).toBe("watching");
    expect(it0.label).toBe("a / SOL");
    expect(it0.alpha).toBeGreaterThan(0.95);
    expect(it0.flash).toBe(0);
    expect(it0.stale).toBe(false);
  });

  it("fades with message age and goes stale at STALE_AFTER_MS", () => {
    const st = build([asset("young", 1000), asset("mid", STALE_AFTER_MS / 2), asset("edge", STALE_AFTER_MS), asset("old", STALE_AFTER_MS + 1)]);
    const items = scene(st);
    const a = (p: string) => item(items, p).alpha;
    expect(a("young")).toBeGreaterThan(a("mid"));
    expect(a("mid")).toBeGreaterThan(a("edge"));
    expect(a("edge")).toBeGreaterThanOrEqual(a("old"));
    expect(a("old")).toBeGreaterThan(0.2);
    expect(item(items, "edge").status).toBe("watching"); // exactly STALE_AFTER_MS is not stale yet (as in Assets)
    expect(item(items, "old").status).toBe("stale");
    expect(item(items, "old").stale).toBe(true);
  });

  it("flashes decay over FLASH_MS from the flash start (animation clock)", () => {
    const st = build([asset("a")]);
    const k = keyOf("a");
    const f = (clock: number) => item(scene(st, new Map([[k, 10_000]]), { ...OPTS, clock }), "a").flash;
    expect(f(10_000)).toBeCloseTo(1, 5);
    expect(f(10_000 + FLASH_MS / 2)).toBeCloseTo(0.5, 5);
    expect(f(10_000 + FLASH_MS)).toBe(0);
    expect(f(10_000 + FLASH_MS * 3)).toBe(0);
  });

  it("reduced motion: no animated flash, only full brightness while recent", () => {
    const st = build([asset("a", STALE_AFTER_MS / 2)]);
    const k = keyOf("a");
    const dim = item(scene(st, new Map(), { ...OPTS, reducedMotion: true }), "a");
    const lit = item(scene(st, new Map([[k, 10_000]]), { ...OPTS, reducedMotion: true }), "a");
    expect(lit.flash).toBe(0);
    expect(lit.alpha).toBe(1);
    expect(dim.alpha).toBeLessThan(1);
  });

  it("marks an open position by market_id or token_id equal to the pool address", () => {
    const st = build([asset("a"), asset("b"), asset("c"), asset("d"), position("a"), position("zzz", "3", "b"), position("c", "0")]);
    const items = scene(st);
    expect(item(items, "a").position).toBe(true);
    expect(item(items, "a").status).toBe("position");
    expect(item(items, "b").position).toBe(true);
    expect(item(items, "c").position).toBe(false); // closed (quantity 0)
    expect(item(items, "d").position).toBe(false);
  });

  it("marks a rejection from the last 30 s with the reason verbatim", () => {
    const st = build([
      asset("a"), asset("b"), asset("c"), asset("d"),
      decision("a", false, 5000, "MIN_NET_EDGE"),
      decision("b", false, REJECTION_WINDOW_MS + 1000),
      decision("c", true, 1000),
      decision("a", false, 20_000, "OLDER_REASON"),
    ]);
    const items = scene(st);
    expect(item(items, "a").rejection).toBe("MIN_NET_EDGE");
    expect(item(items, "a").status).toBe("rejected");
    expect(item(items, "b").rejection).toBeNull();
    expect(item(items, "c").rejection).toBeNull();
    expect(item(items, "d").rejection).toBeNull();
  });

  it("a rejection without reason code uses the neutral label", () => {
    const st = build([asset("a"), decision("a", false, 1000, null)]);
    expect(item(scene(st), "a").rejection).toBe("sin motivo");
  });

  it("intro scales radii from zero, staggered, and finishes at full size", () => {
    const st = build([asset("a", 1000, "1000"), asset("b", 1000, "9000"), asset("c", 1000, "100000")]);
    const full = scene(st);
    const t0 = scene(st, new Map(), { ...OPTS, introStart: 10_000 });
    expect(t0.every((i) => i.r === 0)).toBe(true);
    const mid = scene(st, new Map(), { ...OPTS, introStart: 10_000, clock: 10_250 });
    expect(mid[0].r).toBeGreaterThan(mid[mid.length - 1].r / 2 - 1e-9);
    const done = scene(st, new Map(), { ...OPTS, introStart: 10_000, clock: 12_000 });
    expect(done.map((i) => i.r)).toEqual(full.map((i) => i.r));
    const rm = scene(st, new Map(), { ...OPTS, introStart: 10_000, reducedMotion: true });
    expect(rm.map((i) => i.r)).toEqual(full.map((i) => i.r));
  });

  it("is fast for 300 nodes (scene model + hit test)", () => {
    const msgs: unknown[] = [];
    for (let i = 0; i < 300; i++) msgs.push(asset(`p${i}`, 1000 + i, String(1000 + i * 37), ["a", "b", "c"][i % 3]));
    for (let i = 0; i < 40; i++) msgs.push(position(`p${i * 3}`), decision(`p${i}`, false, 3000, "X", `d${i}`));
    const st = build(msgs);
    const lay = layoutNodes(st.assets, SIZE);
    const flashes = new Map<string, number>();
    sceneModel(st, lay, NOW, flashes, OPTS);
    const times: number[] = [];
    let hits = 0;
    for (let i = 0; i < 15; i++) {
      const t0 = performance.now();
      const items = sceneModel(st, lay, NOW, flashes, OPTS);
      if (hitTest(items, 400 + i, 250) !== null) hits++;
      times.push(performance.now() - t0);
    }
    times.sort((a, b) => a - b);
    const ms = times[7]; // median of 15 runs
    console.log(`sceneModel(300)+hitTest median: ${ms.toFixed(3)} ms (hits ${hits})`);
    expect(ms).toBeLessThan(25);
  });
});

describe("hitTest", () => {
  const items = [
    { key: "a", x: 100, y: 100, r: 10 },
    { key: "b", x: 108, y: 100, r: 10 },
    { key: "c", x: 300, y: 300, r: 3 },
  ] as SceneItem[];
  it("returns the nearest node whose radius (plus slack) covers the point", () => {
    expect(hitTest(items, 101, 100)).toBe("a");
    expect(hitTest(items, 107, 100)).toBe("b");
    expect(hitTest(items, 303, 300)).toBe("c");
    expect(hitTest(items, 200, 200)).toBeNull();
    expect(hitTest([], 1, 1)).toBeNull();
  });
  it("prefers the smallest node when several overlap, then the nearest centre", () => {
    const stack = [
      { key: "big", x: 100, y: 100, r: 20 },
      { key: "small", x: 104, y: 100, r: 3 },
    ] as SceneItem[];
    expect(hitTest(stack, 105, 100)).toBe("small");
    expect(hitTest([...stack].reverse(), 105, 100)).toBe("small");
    expect(hitTest(stack, 90, 100)).toBe("big"); // outside the small node's reach
    const twins = [
      { key: "p", x: 100, y: 100, r: 10 },
      { key: "q", x: 106, y: 100, r: 10 },
    ] as SceneItem[];
    expect(hitTest(twins, 104, 100)).toBe("q");
  });
  it("gives small nodes a minimum hit radius", () => {
    expect(hitTest(items, 300 + 8, 300)).toBe("c");
    expect(hitTest(items, 300 + 20, 300)).toBeNull();
  });
});

describe("tooltipPosition", () => {
  it("sits right and below the pointer, flips near the edges and stays inside", () => {
    expect(tooltipPosition(100, 100, 800, 480, 200, 100)).toEqual({ x: 114, y: 114 });
    const r = tooltipPosition(780, 100, 800, 480, 200, 100);
    expect(r.x + 200).toBeLessThanOrEqual(800);
    expect(r.x).toBeLessThan(780);
    const b = tooltipPosition(100, 470, 800, 480, 200, 100);
    expect(b.y + 100).toBeLessThanOrEqual(480);
    expect(b.y).toBeLessThan(470);
    const tiny = tooltipPosition(5, 5, 100, 60, 200, 100);
    expect(tiny.x).toBeGreaterThanOrEqual(0);
    expect(tiny.y).toBeGreaterThanOrEqual(0);
  });
});
