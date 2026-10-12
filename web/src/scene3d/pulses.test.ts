import { describe, expect, it } from "vitest";
import { MAX_DELTA } from "./placement3d";
import { FLOW_SPEED, LEDGER_INDEX, MAX_PULSES_PER_SECOND, POOL_SIZE, PulseFeeder, PulsePool, RISK_INDEX } from "./pulses";
import { STAGES } from "./stages";
import type { PipelineEvent } from "../store";

const ev = (seq: number, stage = "sources"): PipelineEvent => ({ stage, table: "t", rowId: String(seq), ts: 0, seq });
const state = (events: PipelineEvent[], epoch = 0) => ({ pipelineEvents: events, epoch });

describe("PulsePool", () => {
  it("never exceeds capacity and replaces the oldest pulse", () => {
    const pool = new PulsePool();
    for (let i = 0; i < POOL_SIZE; i++) {
      pool.spawn({ stageIndex: 0, intensity: 0.5, kind: "flow" });
      pool.step(0.001);
    }
    expect(pool.activeCount).toBe(POOL_SIZE);
    // slot 0 is the oldest (largest age)
    const slot = pool.spawn({ stageIndex: 2, intensity: 1, kind: "flow" });
    expect(slot).toBe(0);
    expect(pool.activeCount).toBe(POOL_SIZE);
    expect(pool.stageFrom[0]).toBe(2);
    expect(pool.age[0]).toBe(0);
  });

  it("advances progress, frees finished pulses and returns the active count", () => {
    const pool = new PulsePool();
    const slot = pool.spawn({ stageIndex: 1, intensity: 1, kind: "flow" });
    expect(pool.step(0.05)).toBe(1);
    expect(pool.progress[slot]).toBeCloseTo(FLOW_SPEED * 0.05, 5);
    for (let i = 0; i < 20; i++) pool.step(0.1);
    expect(pool.activeCount).toBe(0);
    expect(pool.active[slot]).toBe(0);
    expect(pool.spawn({ stageIndex: 0, intensity: 1, kind: "flow" })).toBe(slot);
  });

  it("clamps a huge delta to MAX_DELTA and ignores negative or NaN deltas", () => {
    const pool = new PulsePool();
    const s = pool.spawn({ stageIndex: 0, intensity: 1, kind: "flow" });
    pool.step(50);
    expect(pool.progress[s]).toBeCloseTo(FLOW_SPEED * MAX_DELTA, 5);
    const before = pool.progress[s];
    pool.step(-1);
    pool.step(NaN);
    expect(pool.progress[s]).toBe(before);
  });

  it("reset frees everything", () => {
    const pool = new PulsePool();
    for (let i = 0; i < 10; i++) pool.spawn({ stageIndex: 0, intensity: 1, kind: "flow" });
    pool.reset();
    expect(pool.activeCount).toBe(0);
    expect(pool.active.every((a) => a === 0)).toBe(true);
  });

  it("ledger pulses fade in place and are freed", () => {
    const pool = new PulsePool();
    pool.spawn({ stageIndex: LEDGER_INDEX, intensity: 1, kind: "flow" });
    const cols = [0, 10, 20, 30, 40, 50];
    const out = new Float32Array(3 * 4);
    pool.step(0.05);
    expect(pool.writePositions(out, cols)).toBe(1);
    expect(out[0]).toBe(50);
    pool.step(0.1);
    expect(pool.writePositions(out, cols)).toBe(1);
    expect(out[0]).toBe(50);
    for (let i = 0; i < 20; i++) pool.step(0.1);
    expect(pool.activeCount).toBe(0);
    expect(pool.writePositions(out, cols)).toBe(0);
  });

  it("a reject pulse bursts at risk and stays on that column", () => {
    const pool = new PulsePool();
    const s = pool.spawn({ stageIndex: 0, intensity: 1, kind: "reject" });
    expect(pool.kind[s]).toBe(1);
    expect(pool.stageFrom[s]).toBe(RISK_INDEX);
    pool.step(0.05);
    const out = new Float32Array(3);
    pool.writePositions(out, [0, 10, 20, 30, 40, 50]);
    expect(out[0]).toBe(30);
  });

  it("flow pulses interpolate between stage columns", () => {
    const pool = new PulsePool();
    pool.spawn({ stageIndex: 1, intensity: 1, kind: "flow" });
    pool.step(0.05);
    const out = new Float32Array(3);
    pool.writePositions(out, [0, 10, 20, 30, 40, 50]);
    expect(out[0]).toBeCloseTo(10 + 10 * FLOW_SPEED * 0.05, 4);
  });

  it("writePositions never writes past a small output array", () => {
    const pool = new PulsePool();
    for (let i = 0; i < 5; i++) pool.spawn({ stageIndex: 0, intensity: 1, kind: "flow" });
    expect(pool.writePositions(new Float32Array(6), [0, 1, 2, 3, 4, 5])).toBe(2);
  });

  it("is allocation-free: same buffers and lengths across 10 000 spawn/step/write cycles", () => {
    const pool = new PulsePool();
    const before = pool.__buffers().map((x) => x.buffer);
    const lens = pool.__buffers().map((x) => x.length);
    const out = new Float32Array(POOL_SIZE * 3);
    const cols = [0, 1, 2, 3, 4, 5];
    for (let i = 0; i < 10_000; i++) {
      pool.spawn({ stageIndex: i % STAGES.length, intensity: 0.5, kind: i % 7 === 0 ? "reject" : "flow" });
      pool.step(0.016);
      pool.writePositions(out, cols);
      expect(pool.activeCount).toBeLessThanOrEqual(POOL_SIZE);
    }
    const after = pool.__buffers();
    expect(after).toHaveLength(7);
    after.forEach((arr, i) => {
      expect(arr.buffer).toBe(before[i]);
      expect(arr.length).toBe(lens[i]);
      expect(arr.length).toBe(POOL_SIZE);
    });
  });

  it("writeAttributes follows the same compact order as writePositions", () => {
    const pool = new PulsePool();
    pool.spawn({ stageIndex: 0, intensity: 0.2, kind: "flow" });
    const s1 = pool.spawn({ stageIndex: 1, intensity: 0.6, kind: "flow" });
    pool.spawn({ stageIndex: 3, intensity: 0.9, kind: "reject" });
    pool.active[0] = 0; // free slot 0 (simulate a finished pulse) so order is compacted
    pool.step(0.05);
    const cols = [0, 10, 20, 30, 40, 50];
    const pos = new Float32Array(9);
    const attr = { intensity: new Float32Array(3), kind: new Uint8Array(3), progress: new Float32Array(3) };
    expect(pool.writePositions(pos, cols)).toBe(2);
    expect(pool.writeAttributes(attr)).toBe(2);
    expect(attr.intensity[0]).toBeCloseTo(0.6, 5);
    expect(attr.kind[0]).toBe(0);
    expect(pos[0]).toBeCloseTo(10 + 10 * pool.progress[s1], 4);
    expect(attr.kind[1]).toBe(1);
    expect(pos[3]).toBe(30);
    expect(attr.progress[1]).toBeCloseTo(pool.progress[2], 5);
  });
});

describe("PulseFeeder", () => {
  it("does not spawn on the first feed, then only new seqs", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([ev(1), ev(2)]), 0, pool);
    expect(pool.activeCount).toBe(0);
    f.feed(state([ev(1), ev(2), ev(3, "risk"), ev(4, "execution")]), 10, pool);
    expect(pool.activeCount).toBe(2);
    f.feed(state([ev(1), ev(2), ev(3, "risk"), ev(4, "execution")]), 20, pool);
    expect(pool.activeCount).toBe(2);
  });

  it("never throws on an empty ring and spawns the first events after an empty start", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([]), 0, pool);
    f.feed(state([]), 5, pool);
    f.feed(state([ev(1)]), 10, pool);
    expect(pool.activeCount).toBe(1);
  });

  it("an epoch change restarts the cursor at 0 so post-snapshot deltas spawn", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([], 0), 0, pool);
    f.feed(state([ev(301)], 1), 10, pool);
    expect(pool.activeCount).toBe(1);
    expect(f.resets).toBe(1);
    f.feed(state([ev(301)], 1), 20, pool);
    expect(pool.activeCount).toBe(1);
  });

  it("a snapshot with an empty ring spawns nothing and clears pending merges", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder({ maxPerSecond: 1 });
    f.feed(state([], 0), 0, pool);
    f.feed(state([ev(1), ev(2), ev(3)], 0), 10, pool); // 1 spawned, 2 pending
    f.feed(state([], 1), 20, pool);
    expect(f.resets).toBe(1);
    pool.reset();
    f.feed(state([], 1), 2000, pool);
    expect(pool.activeCount).toBe(0);
  });

  it("flags possibly lost events when a full ring is entirely newer than the cursor", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([ev(1)]), 0, pool);
    const full = Array.from({ length: 200 }, (_, i) => ev(100 + i));
    f.feed(state(full), 10, pool);
    expect(f.possiblyLost).toBe(1);
    f.feed(state(full), 20, pool);
    expect(f.possiblyLost).toBe(1);
    f.feed(state([ev(1)]), 30, pool);
    expect(f.possiblyLost).toBe(1);
  });

  it("resync fast-forwards without spawning, merging or counting loss", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([ev(1)]), 0, pool);
    const burst = Array.from({ length: 250 }, (_, i) => ev(100 + i));
    f.resync(state(burst), 20_000);
    expect(pool.activeCount).toBe(0);
    expect(f.possiblyLost).toBe(0);
    expect(f.merged).toBe(0);
    f.feed(state(burst), 20_010, pool);
    expect(pool.activeCount).toBe(0);
    expect(f.possiblyLost).toBe(0);
    expect(f.merged).toBe(0);
    f.feed(state([...burst, ev(999)]), 20_020, pool);
    expect(pool.activeCount).toBe(1);
  });

  it("clears the windows when now goes backwards", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder({ maxPerSecond: 2 });
    f.feed(state([]), 5000, pool);
    f.feed(state([ev(1), ev(2), ev(3)]), 5100, pool);
    expect(f.mergedLastSecond).toBe(1);
    f.feed(state([ev(1), ev(2), ev(3), ev(4), ev(5)]), 100, pool); // clock went back
    expect(pool.activeCount).toBe(4); // 2 + 2: the old window did not block
    expect(f.mergedLastSecond).toBe(0);
  });

  it("window bookkeeping reuses its preallocated buffers", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    const before = f.__buffers().map((b) => b.buffer);
    f.feed(state([]), 0, pool);
    let events: PipelineEvent[] = [];
    for (let t = 1; t <= 3000; t++) {
      events = [...events.slice(-50), ev(t)];
      f.feed(state(events), t * 20, pool);
    }
    f.__buffers().forEach((b, i) => {
      expect(b.buffer).toBe(before[i]);
      expect(b.length).toBe(64);
    });
  });

  it("aggregated pulses of a stage with merged rejects keep kind reject", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder({ maxPerSecond: 1 });
    f.feed(state([]), 0, pool);
    f.feed(state([ev(1, "risk"), ev(2, "risk"), ev(3, "risk")]), 10, pool, (e) => e.seq === 3);
    pool.reset();
    f.feed(state([ev(1, "risk"), ev(2, "risk"), ev(3, "risk")]), 1500, pool);
    expect(pool.activeCount).toBe(1);
    expect(pool.kind[0]).toBe(1);
    expect(pool.stageFrom[0]).toBe(RISK_INDEX);
  });

  it("a seq going backwards without an epoch change restarts the cursor", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([ev(50)]), 0, pool);
    f.feed(state([ev(3), ev(4)]), 10, pool);
    expect(pool.activeCount).toBe(2);
  });

  it("skips unknown stages", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([]), 0, pool);
    f.feed(state([ev(1, "nope"), ev(2, "book")]), 1, pool);
    expect(pool.activeCount).toBe(1);
    expect(pool.stageFrom[0]).toBe(STAGES.indexOf("book"));
  });

  it("marks rejects through the predicate", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([]), 0, pool);
    f.feed(state([ev(1, "risk"), ev(2, "risk")]), 1, pool, (e) => e.seq === 2);
    expect(pool.kind[0]).toBe(0);
    expect(pool.kind[1]).toBe(1);
  });

  it("rate-limits over a sliding second and counts merged events", () => {
    const pool = new PulsePool();
    const f = new PulseFeeder();
    f.feed(state([]), 0, pool);
    const burst = Array.from({ length: 50 }, (_, i) => ev(i + 1, "book"));
    f.feed(state(burst), 100, pool);
    expect(pool.activeCount).toBe(MAX_PULSES_PER_SECOND);
    expect(f.merged).toBe(20);
    expect(f.mergedLastSecond).toBe(20);
    // still inside the window: nothing new can spawn, the aggregate waits
    f.feed(state(burst), 600, pool);
    expect(pool.activeCount).toBe(MAX_PULSES_PER_SECOND);
    // window slid: the aggregated pulse (one per stage) is spawned
    f.feed(state(burst), 1200, pool);
    expect(pool.activeCount).toBe(MAX_PULSES_PER_SECOND + 1);
    const slot = pool.activeCount - 1;
    expect(pool.intensity[slot]).toBeCloseTo(1, 5); // min(1, 0.4 + 0.1*20)
    expect(f.merged).toBe(20); // monotonic, no recount
    expect(f.mergedLastSecond).toBe(0);
  });

  it("is deterministic with an injected clock and sensitive to it", () => {
    const run = (step: number) => {
      const pool = new PulsePool();
      const f = new PulseFeeder({ maxPerSecond: 5 });
      f.feed(state([]), 0, pool);
      let events: PipelineEvent[] = [];
      for (let t = 1; t <= 40; t++) {
        events = [...events, ev(t, STAGES[t % STAGES.length])];
        f.feed(state(events), t * step, pool);
        pool.step(0.05);
      }
      return [f.merged, pool.activeCount, Array.from(pool.stageFrom), Array.from(pool.intensity)];
    };
    expect(run(50)).toEqual(run(50));
    expect(run(50)).not.toEqual(run(500));
  });
});
