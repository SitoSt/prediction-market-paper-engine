import { describe, expect, it } from "vitest";
import { MAX_REJECTS_PER_POLL, RejectWatcher } from "./rejects";
import type { Entry } from "../store";

function entry(seq: number, data: Record<string, unknown>): Entry {
  return { msg: { kind: "decision", ts: "2026-10-12T10:00:00Z", source: "t", mode: "demo" as never, data }, ts: 1000 + seq, seq };
}
const st = (decisions: Map<string, Entry>, epoch = 0) => ({ decisions, epoch });

describe("RejectWatcher", () => {
  it("first poll sets the baseline and returns nothing", () => {
    const w = new RejectWatcher();
    const d = new Map([["a", entry(1, { allowed: false, reason_code: "X" })]]);
    expect(w.poll(st(d))).toEqual([]);
    expect(w.poll(st(d))).toEqual([]);
  });

  it("returns only new rejected decisions, reason verbatim, null when absent", () => {
    const w = new RejectWatcher();
    const d = new Map<string, Entry>();
    w.poll(st(d));
    d.set("a", entry(1, { allowed: false, reason_code: "kill_switch", market_id: "m1" }));
    d.set("b", entry(2, { allowed: true, reason_code: null }));
    d.set("c", entry(3, { allowed: false }));
    d.set("e", entry(4, { allowed: false, reason_code: "" }));
    const got = w.poll(st(d));
    expect(got.map((r) => [r.key, r.reasonCode, r.marketId, r.seq])).toEqual([
      ["a", "kill_switch", "m1", 1],
      ["c", null, null, 3],
      ["e", null, null, 4],
    ]);
    expect(w.poll(st(d))).toEqual([]);
  });

  it("ignores non-boolean or missing allowed", () => {
    const w = new RejectWatcher();
    const d = new Map<string, Entry>();
    w.poll(st(d));
    d.set("a", entry(1, { allowed: "false" }));
    d.set("b", entry(2, { allowed: 0 }));
    d.set("c", entry(3, {}));
    d.set("e", entry(4, { allowed: null }));
    expect(w.poll(st(d))).toEqual([]);
  });

  it("an epoch change resets the baseline: snapshot decisions are never replayed", () => {
    const w = new RejectWatcher();
    w.poll(st(new Map(), 0));
    const snap = new Map([["a", entry(1, { allowed: false, reason_code: "X" }), ], ["b", entry(2, { allowed: false, reason_code: "Y" })]]);
    expect(w.poll(st(snap, 1))).toEqual([]);
    snap.set("c", entry(3, { allowed: false, reason_code: "Z" }));
    expect(w.poll(st(snap, 1)).map((r) => r.reasonCode)).toEqual(["Z"]);
  });

  it("caps each poll to the newest 10 and counts the rest as skipped", () => {
    const w = new RejectWatcher();
    const d = new Map<string, Entry>();
    w.poll(st(d));
    for (let i = 1; i <= 25; i++) d.set(`k${i}`, entry(i, { allowed: false, reason_code: `R${i}` }));
    const got = w.poll(st(d));
    expect(got).toHaveLength(MAX_REJECTS_PER_POLL);
    expect(got[0].seq).toBe(16);
    expect(got[9].seq).toBe(25);
    expect(w.skipped).toBe(15);
  });

  it("is deterministic and keeps no per-decision memory", () => {
    const run = () => {
      const w = new RejectWatcher();
      const d = new Map<string, Entry>();
      w.poll(st(d));
      d.set("a", entry(1, { allowed: false, reason_code: "A" }));
      return w.poll(st(d));
    };
    expect(run()).toEqual(run());
    const w = new RejectWatcher();
    expect(Object.keys(w).sort()).toEqual(["cursor", "epoch", "skippedTotal"]);
  });

  describe("meme trades and resync", () => {
    const trade = (seq: number, data: Record<string, unknown>): Entry => ({
      msg: { kind: "fill", ts: "2026-10-12T10:00:00Z", source: "t", mode: "demo" as never, data }, ts: 1000 + seq, seq,
    });
    const st2 = (decisions: Map<string, Entry>, fills: Map<string, Entry>, epoch = 0) => ({ decisions, fills, epoch });

    it("new fills with status rejected are rejections (reason as code); filled/marked are not", () => {
      const w = new RejectWatcher();
      const d = new Map<string, Entry>();
      const f = new Map<string, Entry>();
      w.poll(st2(d, f));
      f.set("t1", trade(1, { status: "rejected", reason: "no_liquidity", pool_address: "p1" }));
      f.set("t2", trade(2, { status: "filled", pool_address: "p1" }));
      f.set("t3", trade(3, { status: "marked", pool_address: "p1" }));
      f.set("t4", trade(4, { status: "rejected", pool_address: "p2" }));
      d.set("d1", entry(5, { allowed: false, reason_code: "R" }));
      const got = w.poll(st2(d, f));
      expect(got.map((r) => [r.key, r.reasonCode, r.marketId])).toEqual([
        ["t1", "no_liquidity", "p1"], ["t4", null, "p2"], ["d1", "R", null],
      ]);
      expect(w.poll(st2(d, f))).toEqual([]);
    });

    it("existing rejected fills are baseline, never replayed (first poll and epoch change)", () => {
      const w = new RejectWatcher();
      const f = new Map([["t1", trade(1, { status: "rejected", reason: "X" })]]);
      expect(w.poll(st2(new Map(), f))).toEqual([]);
      expect(w.poll(st2(new Map(), f, 1))).toEqual([]);
      expect(w.poll(st2(new Map(), f, 1))).toEqual([]);
    });

    it("the cap also applies across decisions and fills", () => {
      const w = new RejectWatcher();
      const f = new Map<string, Entry>();
      w.poll(st2(new Map(), f));
      for (let i = 1; i <= 12; i++) f.set(`t${i}`, trade(i, { status: "rejected", reason: `R${i}` }));
      expect(w.poll(st2(new Map(), f))).toHaveLength(MAX_REJECTS_PER_POLL);
      expect(w.skipped).toBe(2);
    });

    it("resync skips the backlog without spawning or counting it as skipped", () => {
      const w = new RejectWatcher();
      const d = new Map<string, Entry>();
      w.poll(st(d));
      for (let i = 1; i <= 250; i++) d.set(`k${i}`, entry(i, { allowed: false, reason_code: "R" }));
      w.resync(st(d));
      expect(w.poll(st(d))).toEqual([]);
      expect(w.skipped).toBe(0);
      d.set("n", entry(251, { allowed: false, reason_code: "N" }));
      expect(w.poll(st(d)).map((r) => r.reasonCode)).toEqual(["N"]);
    });
  });
});
