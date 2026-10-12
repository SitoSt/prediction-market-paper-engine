import { describe, expect, it } from "vitest";
import { MAX_NODES } from "../map/layout";
import type { Entry } from "../store";
import type { StageInfo } from "./stages";
import { RADIUS_SCALE, DAMP_LAMBDA, DEFAULT_COLUMN_GAP, DEFAULT_HEIGHT, DEFAULT_LANE_GAP, DENSE_MIN, DENSE_REF, MAX_DELTA, MOVE_EPSILON, damp, createPlacementMemo, placeNodes, sceneExtents, stepInto, stepNodes, type Metric, type Node3D, type Pos3 } from "./placement3d";

const NOW = Date.parse("2026-10-12T10:00:00Z");
let seq = 0;
const asset = (key: string, network: string, liq: string | null, price: string | null = null, ts = NOW - 1000): [string, Entry] => [
  key,
  {
    msg: { kind: "asset_tick", ts: new Date(Number.isFinite(ts) ? ts : 0).toISOString(), source: "t", mode: "demo", data: { network, pool_address: key, liquidity_usd: liq, price_usd: price } },
    ts,
    seq: ++seq,
  },
];
const info = (stage: StageInfo["stage"], o: Partial<StageInfo> = {}): StageInfo => ({ stage, rejected: false, reasonCode: null, stale: false, lastEventTs: null, ...o });
const place = (rows: [string, Entry][], stages: [string, StageInfo][] = [], metric: Metric = "liquidity", extra: object = {}) =>
  placeNodes(new Map(rows), new Map(stages), { metric, now: NOW, ...extra });
const byKey = (nodes: Node3D[]) => new Map(nodes.map((n) => [n.key, n]));

function many(n: number, network = "solana"): [string, Entry][] {
  return Array.from({ length: n }, (_, i) => asset(`P${String(i).padStart(4, "0")}`, network, String(1000 + ((i * 7919) % 5000)) + ".5"));
}

describe("placeNodes: columns, lanes, determinism", () => {
  it("puts x in the stage's column, missing stage in sources", () => {
    const rows = [asset("a", "n", "100"), asset("b", "n", "100"), asset("c", "n", "100")];
    const { nodes } = place(rows, [["a", info("sources")], ["b", info("ledger")]]);
    const m = byKey(nodes);
    const cell = DEFAULT_COLUMN_GAP * 0.5;
    expect(Math.abs(m.get("a")!.x - -2.5 * DEFAULT_COLUMN_GAP)).toBeLessThan(cell);
    expect(Math.abs(m.get("b")!.x - 2.5 * DEFAULT_COLUMN_GAP)).toBeLessThan(cell);
    expect(Math.abs(m.get("c")!.x - -2.5 * DEFAULT_COLUMN_GAP)).toBeLessThan(cell);
    expect(m.get("c")!.stage).toBe("sources");
  });

  it("carries stale and rejected from the stage info", () => {
    const { nodes } = place([asset("a", "n", "1"), asset("b", "n", "1")], [["a", info("risk", { rejected: true, stale: true })], ["b", info("risk")]]);
    const m = byKey(nodes);
    expect([m.get("a")!.stale, m.get("a")!.rejected]).toEqual([true, true]);
    expect([m.get("b")!.stale, m.get("b")!.rejected]).toEqual([false, false]);
  });

  it("lanes: networks sorted by name, equally spaced, centred, independent of arrival", () => {
    const rows = [asset("a", "zeta", "1"), asset("b", "alpha", "1"), asset("c", "mid", "1"), asset("d", "alpha", "1")];
    const r1 = byKey(place(rows).nodes);
    const r2 = byKey(place([...rows].reverse()).nodes);
    const lane = (k: string) => Math.round(r1.get(k)!.z / DEFAULT_LANE_GAP) + 0; // + 0 turns -0 into 0
    expect(lane("b")).toBe(-1);
    expect(lane("c")).toBe(0);
    expect(lane("a")).toBe(1);
    expect(lane("d")).toBe(lane("b")); // same network, same lane
    for (const k of ["a", "b", "c", "d"]) expect(r2.get(k)).toEqual(r1.get(k));
  });

  it("is deterministic and independent of arrival order", () => {
    const rows = many(80);
    const a = place(rows).nodes;
    const b = place([...rows].reverse()).nodes;
    expect(byKey(b)).toEqual(byKey(a));
    expect(place(rows).nodes).toEqual(a);
  });

  it("x and z do not depend on liquidity (y and radius may)", () => {
    const rows = many(60);
    const shuffled = rows.map(([k], i): [string, Entry] => asset(k, "solana", String(1000 + ((i * 31 + 17) % 97) * 100)));
    const a = byKey(place(rows).nodes);
    const b = byKey(place(shuffled).nodes);
    let yChanged = 0;
    for (const [k, n] of a) {
      expect(b.get(k)!.x).toBe(n.x);
      expect(b.get(k)!.z).toBe(n.z);
      if (b.get(k)!.y !== n.y) yChanged++;
    }
    expect(yChanged).toBeGreaterThan(0);
  });

  it("300 nodes in one column and network never share an exact position", () => {
    const { nodes } = place(many(300));
    expect(nodes).toHaveLength(300);
    expect(new Set(nodes.map((n) => `${n.x},${n.z}`)).size).toBe(300);
    for (const n of nodes) expect(Math.abs(n.z)).toBeLessThan(DEFAULT_LANE_GAP); // one network: the lane spans the whole 2 x laneGap plane depth
  });

  it("adding a node only moves nodes it collides with (probed after it)", () => {
    const rows = many(120);
    const before = byKey(place(rows).nodes);
    const after = byKey(place([...rows, asset("NEW-ONE", "solana", "2000")]).nodes);
    const moved = [...before.keys()].filter((k) => before.get(k)!.x !== after.get(k)!.x || before.get(k)!.z !== after.get(k)!.z);
    expect(moved.length).toBeLessThanOrEqual(3);
  });

  it("returns the top maxNodes by liquidity and counts the hidden rest", () => {
    const rows = many(MAX_NODES + 25);
    const { nodes, hidden } = place(rows);
    expect(nodes).toHaveLength(MAX_NODES);
    expect(hidden).toBe(25);
    const kept = new Set(nodes.map((n) => n.key));
    const liq = (k: string) => Number(rows.find(([key]) => key === k)![1].msg.data.liquidity_usd);
    const dropped = rows.map(([k]) => k).filter((k) => !kept.has(k));
    expect(Math.max(...dropped.map(liq))).toBeLessThanOrEqual(Math.min(...[...kept].map(liq)));
    const small = place(many(10), [], "liquidity", { maxNodes: 4 });
    expect([small.nodes.length, small.hidden]).toEqual([4, 6]);
  });

  it("radius follows liquidity rank, in world units", () => {
    const { nodes } = place([asset("big", "n", "9000000"), asset("small", "n", "1500"), asset("none", "n", null)]);
    const m = byKey(nodes);
    expect(m.get("big")!.radius).toBeGreaterThan(m.get("small")!.radius);
    expect(m.get("small")!.radius).toBeGreaterThan(m.get("none")!.radius);
    expect(m.get("big")!.radius).toBeLessThan(2);
  });
});

describe("placeNodes: y by metric", () => {
  const y = (rows: [string, Entry][], metric: Metric) => byKey(place(rows, [], metric).nodes);

  it("liquidity: ordered by rank, ties share, missing/invalid is 0, within [0, height]", () => {
    const m = y([asset("lo", "n", "10"), asset("hi", "n", "99999999999999999999.5"), asset("tie1", "n", "50"), asset("tie2", "n", "50.0"), asset("nul", "n", null), asset("bad", "n", "abc")], "liquidity");
    expect(m.get("nul")!.y).toBe(0);
    expect(m.get("bad")!.y).toBe(0);
    expect(m.get("lo")!.y).toBeGreaterThan(0);
    expect(m.get("tie1")!.y).toBe(m.get("tie2")!.y);
    expect(m.get("lo")!.y).toBeLessThan(m.get("tie1")!.y);
    expect(m.get("tie1")!.y).toBeLessThan(m.get("hi")!.y);
    expect(m.get("hi")!.y).toBe(DEFAULT_HEIGHT);
  });

  it("liquidity: compares decimal text, not floats", () => {
    const m = y([asset("a", "n", "0.1234567890123456781"), asset("b", "n", "0.1234567890123456782")], "liquidity");
    expect(m.get("a")!.y).toBeLessThan(m.get("b")!.y);
  });

  it("relativePrice: ranks within the node's own network", () => {
    const m = y(
      [asset("a1", "A", "1", "0.001"), asset("a2", "A", "1", "0.002"), asset("b1", "B", "1", "5000"), asset("b2", "B", "1", "9000"), asset("b3", "B", "1", null), asset("tieA", "A", "1", "0.0020")],
      "relativePrice",
    );
    expect(m.get("a1")!.y).toBeLessThan(m.get("a2")!.y);
    expect(m.get("a2")!.y).toBe(m.get("tieA")!.y);
    expect(m.get("a2")!.y).toBe(m.get("b2")!.y); // top of its own network
    expect(m.get("b1")!.y).toBeLessThan(m.get("b2")!.y);
    expect(m.get("b3")!.y).toBe(0);
  });

  it("age: newest lowest, oldest highest, ties share, non-finite ts oldest", () => {
    const rows = [asset("new", "n", "1", null, NOW - 1000), asset("mid", "n", "1", null, NOW - 50_000), asset("old", "n", "1", null, NOW - 900_000), asset("twin", "n", "1", null, NOW - 50_000), asset("nan", "n", "1", null, Number.NaN)];
    const m = y(rows, "age");
    expect(m.get("new")!.y).toBe(0);
    expect(m.get("mid")!.y).toBe(m.get("twin")!.y);
    expect(m.get("mid")!.y).toBeLessThan(m.get("old")!.y);
    expect(m.get("old")!.y).toBeLessThan(m.get("nan")!.y);
    expect(m.get("nan")!.y).toBe(DEFAULT_HEIGHT);
    expect(y([asset("only", "n", "1")], "age").get("only")!.y).toBe(0);
  });

  it("respects a custom height", () => {
    const { nodes } = place([asset("a", "n", "1"), asset("b", "n", "2")], [], "liquidity", { height: 4 });
    expect(Math.max(...nodes.map((n) => n.y))).toBe(4);
  });

  it("an empty map gives nothing", () => {
    expect(place([])).toEqual({ nodes: [], hidden: 0 });
  });
});

describe("placeNodes: dense stage", () => {
  const pairStats = (nodes: Node3D[]) => {
    let minDist = Infinity;
    let minRatio = Infinity;
    let overlaps = 0;
    let pairs = 0;
    for (let i = 0; i < nodes.length; i++)
      for (let j = i + 1; j < nodes.length; j++) {
        const a = nodes[i];
        const b = nodes[j];
        const d = Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
        const dxz = Math.hypot(a.x - b.x, a.z - b.z);
        minDist = Math.min(minDist, dxz);
        minRatio = Math.min(minRatio, d / (a.radius + b.radius));
        if (d < a.radius + b.radius) overlaps++;
        pairs++;
      }
    return { minDist, minRatio, overlapFraction: overlaps / pairs };
  };

  it("300 nodes in one stage and network spread over the whole plane", () => {
    const { nodes } = place(many(300));
    const xs = nodes.map((n) => n.x);
    const zs = nodes.map((n) => n.z);
    const w = Math.max(...xs) - Math.min(...xs);
    const d = Math.max(...zs) - Math.min(...zs);
    console.log(`dense 300: x span ${w.toFixed(2)}, z span ${d.toFixed(2)}`);
    expect(w).toBeGreaterThan(0.9 * DEFAULT_COLUMN_GAP * 0.8);
    expect(d).toBeGreaterThan(0.9 * 2 * DEFAULT_LANE_GAP * 0.8);
  });

  it("300 nodes are small distinguishable dots: few overlapping pairs", () => {
    const { nodes } = place(many(300));
    const s = pairStats(nodes);
    console.log(`dense 300: min xz dist ${s.minDist.toFixed(3)}, min dist/(r1+r2) ${s.minRatio.toFixed(3)}, overlap ${(s.overlapFraction * 100).toFixed(3)}%`);
    const maxR = Math.max(...nodes.map((n) => n.radius));
    expect(maxR).toBeLessThanOrEqual(1.2 * DENSE_MIN + 1e-9);
    expect(s.minDist).toBeGreaterThan(0.1);
    expect(s.overlapFraction).toBeLessThan(0.002);
  });

  it("the density scale keeps the rank-based order of sizes and leaves sparse cells alone", () => {
    const dense = byKey(place(many(300)).nodes);
    const ranked = [...dense.values()].sort((a, b) => a.y - b.y);
    expect(Math.max(...ranked.map((n) => n.radius))).toBeGreaterThan(Math.min(...ranked.map((n) => n.radius)));
    const sparse = place([asset("big", "solana", "9000000")]).nodes[0];
    expect(sparse.radius).toBeGreaterThan(1.1);
    expect(DENSE_REF).toBe(12);
  });
});

describe("placeNodes: cost", () => {
  it("places 300 assets quickly", () => {
    const rows = many(300);
    const stages = rows.map(([k], i): [string, StageInfo] => [k, info(i % 3 === 0 ? "risk" : "sources")]);
    place(rows, stages);
    const times: number[] = [];
    for (let i = 0; i < 9; i++) {
      const t0 = performance.now();
      place(rows, stages, "relativePrice");
      times.push(performance.now() - t0);
    }
    times.sort((a, b) => a - b);
    const median = times[4];
    console.log(`placeNodes(300) median ~ ${median.toFixed(2)} ms`);
    expect(median).toBeLessThan(50);
    const dense = many(300);
    place(dense);
    const dt: number[] = [];
    for (let i = 0; i < 9; i++) {
      const t0 = performance.now();
      place(dense);
      dt.push(performance.now() - t0);
    }
    dt.sort((a, b) => a - b);
    console.log(`placeNodes(300, one dense cell) median ~ ${dt[4].toFixed(2)} ms`);
    expect(dt[4]).toBeLessThan(50);
  });
});

describe("damp", () => {
  it("moves towards the target without overshooting and converges", () => {
    let v = 0;
    for (let i = 0; i < 200; i++) {
      const next = damp(v, 10, DAMP_LAMBDA, 1 / 60);
      expect(next).toBeGreaterThanOrEqual(v);
      expect(next).toBeLessThanOrEqual(10);
      v = next;
    }
    expect(v).toBeCloseTo(10, 6);
    expect(damp(10, -4, DAMP_LAMBDA, 50)).toBeGreaterThanOrEqual(-4);
    expect(damp(10, -4, DAMP_LAMBDA, 50)).toBeCloseTo(-4, 9);
  });

  it("is framerate independent", () => {
    let a = 0;
    for (let i = 0; i < 60; i++) a = damp(a, 1, DAMP_LAMBDA, 1 / 60);
    let b = 0;
    for (let i = 0; i < 30; i++) b = damp(b, 1, DAMP_LAMBDA, 1 / 30);
    expect(a).toBeCloseTo(b, 9);
  });

  it("returns current for a non-finite target", () => {
    expect(damp(3, Number.NaN, DAMP_LAMBDA, 0.1)).toBe(3);
    expect(damp(3, Infinity, DAMP_LAMBDA, 0.1)).toBe(3);
  });

  it("returns current for delta <= 0 or NaN", () => {
    expect(damp(3, 9, DAMP_LAMBDA, 0)).toBe(3);
    expect(damp(3, 9, DAMP_LAMBDA, -1)).toBe(3);
    expect(damp(3, 9, DAMP_LAMBDA, Number.NaN)).toBe(3);
  });
});

describe("stepNodes", () => {
  const target = (key: string, x: number, y: number, z: number): Node3D => ({ key, stage: "sources", x, y, z, radius: 1, stale: false, rejected: false });

  it("clamps a huge delta to MAX_DELTA", () => {
    const cur = new Map<string, Pos3>([["a", { x: 0, y: 0, z: 0 }]]);
    const huge = stepNodes(cur, [target("a", 10, 10, 10)], 30, false).get("a")!;
    const capped = stepNodes(cur, [target("a", 10, 10, 10)], MAX_DELTA, false).get("a")!;
    expect(huge).toEqual(capped);
    expect(huge.x).toBeGreaterThan(0);
    expect(huge.x).toBeLessThan(10);
  });

  it("reducedMotion jumps to the exact targets", () => {
    const cur = new Map<string, Pos3>([["a", { x: 0, y: 0, z: 0 }]]);
    expect(stepNodes(cur, [target("a", 1, 2, 3)], 0.016, true).get("a")).toEqual({ x: 1, y: 2, z: 3 });
  });

  it("new keys start at their target, removed keys are dropped, input is not mutated", () => {
    const start: Pos3 = { x: 0, y: 0, z: 0 };
    const cur = new Map<string, Pos3>([["gone", { x: 5, y: 5, z: 5 }], ["a", start]]);
    const out = stepNodes(cur, [target("a", 8, 0, 0), target("fresh", 4, 4, 4)], 0.016, false);
    expect([...out.keys()].sort()).toEqual(["a", "fresh"]);
    expect(out.get("fresh")).toEqual({ x: 4, y: 4, z: 4 });
    expect(out.get("a")).not.toBe(start);
    expect(start).toEqual({ x: 0, y: 0, z: 0 });
    expect(cur.has("gone")).toBe(true);
  });

  it("zero or negative delta keeps positions", () => {
    const cur = new Map<string, Pos3>([["a", { x: 1, y: 1, z: 1 }]]);
    expect(stepNodes(cur, [target("a", 9, 9, 9)], 0, false).get("a")).toEqual({ x: 1, y: 1, z: 1 });
    expect(stepNodes(cur, [target("a", 9, 9, 9)], -3, false).get("a")).toEqual({ x: 1, y: 1, z: 1 });
  });
});

describe("stepInto", () => {
  const mk = (key: string, x: number, y: number, z: number): Node3D => ({ key, stage: "sources", x, y, z, radius: 1, stale: false, rejected: false });
  const targetsOf = [mk("a", 10, -4, 7), mk("b", 0.5, 20, -9), mk("c", 3, 3, 3)];
  const packed = (): Float32Array => Float32Array.from(targetsOf.flatMap((n) => [n.x, n.y, n.z]));

  it("matches stepNodes frame by frame (within the arrival epsilon)", () => {
    const start = [{ x: 0, y: 0, z: 0 }, { x: -3, y: 5, z: 2 }, { x: 3, y: 3, z: 3 }];
    let cur = new Map<string, Pos3>(targetsOf.map((n, i) => [n.key, start[i]]));
    const pos = Float32Array.from(start.flatMap((p) => [p.x, p.y, p.z]));
    const tg = packed();
    for (let f = 0; f < 90; f++) {
      const dt = f % 7 === 0 ? 0.5 : 1 / 60; // includes clamped deltas
      cur = stepNodes(cur, targetsOf, dt, false);
      stepInto(pos, tg, 3, dt, false);
      targetsOf.forEach((n, i) => {
        const r = cur.get(n.key)!;
        expect(Math.abs(pos[i * 3] - r.x)).toBeLessThanOrEqual(MOVE_EPSILON + 1e-4);
        expect(Math.abs(pos[i * 3 + 1] - r.y)).toBeLessThanOrEqual(MOVE_EPSILON + 1e-4);
        expect(Math.abs(pos[i * 3 + 2] - r.z)).toBeLessThanOrEqual(MOVE_EPSILON + 1e-4);
      });
    }
  });

  it("reducedMotion jumps to the exact targets and reports no motion", () => {
    const pos = new Float32Array(9);
    const tg = packed();
    expect(stepInto(pos, tg, 3, 0.016, true)).toBe(false);
    expect([...pos]).toEqual([...tg]);
  });

  it("clamps a huge delta to MAX_DELTA", () => {
    const a = new Float32Array(3);
    const b = new Float32Array(3);
    const tg = Float32Array.from([10, 10, 10]);
    stepInto(a, tg, 1, 30, false);
    stepInto(b, tg, 1, MAX_DELTA, false);
    expect([...a]).toEqual([...b]);
    expect(a[0]).toBeGreaterThan(0);
    expect(a[0]).toBeLessThan(10);
  });

  it("is NaN-safe: a bad target is skipped, a bad current snaps, a bad delta does not move", () => {
    const pos = Float32Array.from([1, 1, 1, Number.NaN, 0, 0]);
    const tg = Float32Array.from([Number.NaN, 5, 5, 4, 4, 4]);
    stepInto(pos, tg, 2, 0.05, false);
    expect(pos[0]).toBe(1);
    expect(pos[1]).toBeGreaterThan(1);
    expect(pos[3]).toBe(4);
    const same = Float32Array.from([1, 1, 1]);
    expect(stepInto(same, Float32Array.from([9, 9, 9]), 1, Number.NaN, false)).toBe(true);
    expect([...same]).toEqual([1, 1, 1]);
  });

  it("returns true while moving, then snaps onto the target and returns false", () => {
    const pos = new Float32Array(3);
    const tg = Float32Array.from([5, 0, 0]);
    let frames = 0;
    while (stepInto(pos, tg, 1, 1 / 60, false)) {
      frames++;
      expect(frames).toBeLessThan(1000);
    }
    expect(pos[0]).toBe(5);
    expect(Math.abs(5 - pos[0])).toBeLessThanOrEqual(MOVE_EPSILON);
    expect(stepInto(pos, tg, 1, 1 / 60, false)).toBe(false);
  });

  it("only steps `count` nodes", () => {
    const pos = new Float32Array(6);
    stepInto(pos, Float32Array.from([5, 5, 5, 5, 5, 5]), 1, 0.05, false);
    expect(pos[3]).toBe(0);
    expect(pos[0]).toBeGreaterThan(0);
  });
});

describe("sceneExtents", () => {
  it("derives column positions and extents from the placement defaults", () => {
    const { columnX, extents } = sceneExtents(3);
    expect(columnX).toHaveLength(6);
    expect(columnX[0]).toBe(-2.5 * DEFAULT_COLUMN_GAP);
    expect(columnX[5]).toBe(2.5 * DEFAULT_COLUMN_GAP);
    expect(extents).toEqual({ width: 6 * DEFAULT_COLUMN_GAP, depth: 3 * DEFAULT_LANE_GAP, height: DEFAULT_HEIGHT });
  });
  it("keeps at least two lanes of depth and survives bad counts", () => {
    for (const n of [0, 1, -3, NaN, Infinity]) expect(sceneExtents(n).extents.depth).toBe(2 * DEFAULT_LANE_GAP);
  });
  it("honours custom gaps and matches where placeNodes puts the columns", () => {
    const o = { columnGap: 7, laneGap: 5, height: 4 };
    const { columnX, extents } = sceneExtents(2, o);
    expect(extents).toEqual({ width: 42, depth: 10, height: 4 });
    const { nodes } = place([asset("a", "n", "100")], [["a", info("ledger")]], "liquidity", o);
    expect(Math.abs(nodes[0].x - columnX[5])).toBeLessThanOrEqual(7 * 0.35 + 1e-9);
  });
});

describe("createPlacementMemo", () => {
  const withData = (key: string, over: Record<string, unknown>, ts?: number): [string, Entry] => {
    const [k, e] = asset(key, "n", "100", "1.5", ts);
    return [k, { ...e, msg: { ...e.msg, data: { ...e.msg.data, ...over } } }];
  };
  const run = (memo: ReturnType<typeof createPlacementMemo>, rows: [string, Entry][], metric: Metric, stages: [string, StageInfo][] = []) =>
    memo(new Map(rows), new Map(stages), { metric, now: NOW });

  it("returns the same result for a price-only tick under liquidity and age-free metrics", () => {
    const memo = createPlacementMemo();
    const a = run(memo, [withData("a", {}), withData("b", { liquidity_usd: "50" })], "liquidity");
    const b = run(memo, [withData("a", { price_usd: "9.9" }, NOW), withData("b", { liquidity_usd: "50" }, NOW)], "liquidity");
    expect(b).toBe(a);
  });

  it("recomputes on liquidity, network, stage flags and metric changes", () => {
    const memo = createPlacementMemo();
    const base = run(memo, [withData("a", {})], "liquidity");
    expect(run(memo, [withData("a", { liquidity_usd: "101" })], "liquidity")).not.toBe(base);
    const l = run(memo, [withData("a", { liquidity_usd: "101" })], "liquidity");
    expect(run(memo, [withData("a", { liquidity_usd: "101", network: "m" })], "liquidity")).not.toBe(l);
    const n = run(memo, [withData("a", { liquidity_usd: "101", network: "m" })], "liquidity");
    expect(run(memo, [withData("a", { liquidity_usd: "101", network: "m" })], "liquidity", [["a", info("risk", { rejected: true })]])).not.toBe(n);
    const s = run(memo, [withData("a", { liquidity_usd: "101", network: "m" })], "liquidity", [["a", info("risk", { rejected: true })]]);
    expect(run(memo, [withData("a", { liquidity_usd: "101", network: "m" })], "age", [["a", info("risk", { rejected: true })]])).not.toBe(s);
  });

  it("follows price only for relativePrice and ts only for age", () => {
    const memo = createPlacementMemo();
    const p1 = run(memo, [withData("a", {}), withData("b", { price_usd: "2" })], "relativePrice");
    expect(run(memo, [withData("a", {}), withData("b", { price_usd: "2" })], "relativePrice")).toBe(p1);
    expect(run(memo, [withData("a", {}), withData("b", { price_usd: "0.5" })], "relativePrice")).not.toBe(p1);
    const a1 = run(memo, [withData("a", {}, NOW - 5000), withData("b", {}, NOW - 1000)], "age");
    expect(run(memo, [withData("a", { price_usd: "7" }, NOW - 5000), withData("b", {}, NOW - 1000)], "age")).toBe(a1);
    expect(run(memo, [withData("a", {}, NOW - 100), withData("b", {}, NOW - 1000)], "age")).not.toBe(a1);
  });
});

describe("node size", () => {
  it("keeps nodes readable: world radius from about 0.2 to 1.2 (x1.5 on the small end)", () => {
    expect(RADIUS_SCALE).toBeCloseTo(0.075, 9);
    const { nodes } = place([...many(40), asset("big", "solana", "9999999")]);
    for (const n of nodes) {
      expect(n.radius).toBeGreaterThanOrEqual(0.2 * 0.75); // 41 nodes in one lane: density factor ~0.76
      expect(n.radius).toBeLessThanOrEqual(1.2);
    }
  });
});
