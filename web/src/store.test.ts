import { describe, expect, it } from "vitest";
import {
  applyFrame, assetKey, initialState, MAX_ASSETS, MAX_DECISIONS, MAX_EQUITY_POINTS, MAX_FILLS, MAX_PIPELINE_EVENTS, noteDropped, setConnected,
} from "./store";
import { isFrame, type Frame, type Message } from "./wire";

function msg(kind: string, ts: string, data: Record<string, unknown>): Message {
  return { kind, ts, source: "t", mode: "demo", data };
}
function frame(type: "snapshot" | "delta", messages: Message[], mode: Frame["mode"] = "demo"): Frame {
  return { type, mode, messages };
}
const T = (s: number) => new Date(Date.UTC(2026, 9, 11, 10, 0, 0) + s * 1000).toISOString();
const fill = (id: string, s = 0) => msg("fill", T(s), { run_id: "r", fill_id: id });

describe("applyFrame", () => {
  it("a snapshot replaces everything and sets mode", () => {
    let st = applyFrame(initialState(), frame("snapshot", [fill("a"), msg("bogus", T(0), {})], "synthetic"), 1);
    expect(st.mode).toBe("synthetic");
    expect(st.fills.size).toBe(1);
    expect(st.dropped).toBe(1);
    st = applyFrame(st, frame("snapshot", [fill("b")], "live"), 2);
    expect([...st.fills.keys()]).toEqual(["r\u001fb"]);
    expect(st.mode).toBe("live");
    expect(st.dropped).toBe(0);
  });

  it("a snapshot keeps the connection flag", () => {
    const st = applyFrame(setConnected(initialState(), true), frame("snapshot", []), 1);
    expect(st.connected).toBe(true);
  });

  it("a delta repeating a fill does not duplicate it", () => {
    let st = applyFrame(initialState(), frame("snapshot", [fill("a")]), 1);
    st = applyFrame(st, frame("delta", [fill("a"), fill("b", 1)]), 2);
    expect(st.fills.size).toBe(2);
  });

  it("keys engine fills per run: same fill_id in two runs gives two entries, a repeat gives one", () => {
    const f = (run: string, s = 0) => msg("fill", T(s), { run_id: run, fill_id: "i1:0" });
    const st = applyFrame(initialState(), frame("snapshot", [f("A"), f("B"), f("A", 1)]), 1);
    expect(st.fills.size).toBe(2);
  });

  it("keys meme trades by run_id + trade_id, deduplicates them and drops fills with no id at all", () => {
    const trade = (id: string, s = 0) => msg("fill", T(s), { run_id: "r", trade_id: id, pool_address: "p" });
    let st = applyFrame(initialState(), frame("snapshot", [trade("t1"), trade("t2", 1), fill("t1", 2)]), 1);
    expect(st.fills.size).toBe(3);
    expect(st.dropped).toBe(0);
    st = applyFrame(st, frame("delta", [trade("t1"), msg("fill", T(3), { run_id: "r" })]), 2);
    expect(st.fills.size).toBe(3);
    expect(st.dropped).toBe(1);
  });

  it("does not mutate the previous state", () => {
    const a = applyFrame(initialState(), frame("snapshot", [fill("a")]), 1);
    const b = applyFrame(a, frame("delta", [fill("b", 1)]), 2);
    expect(a.fills.size).toBe(1);
    expect(b).not.toBe(a);
    expect(b.fills).not.toBe(a.fills);
  });

  it("keeps the latest portfolio by message ts, not by arrival", () => {
    const p = (s: number, cash: string) => msg("portfolio", T(s), { run_id: "r", cash });
    let st = applyFrame(initialState(), frame("delta", [p(10, "new")]), 1);
    st = applyFrame(st, frame("delta", [p(5, "old")]), 2);
    expect(st.portfolios.get("r")?.msg.data.cash).toBe("new");
    st = applyFrame(st, frame("delta", [p(20, "newer")]), 3);
    expect(st.portfolios.get("r")?.msg.data.cash).toBe("newer");
  });

  it("keys positions by run, market and token", () => {
    const pos = (token: string) => msg("position", T(0), { run_id: "r", market_id: "m", token_id: token });
    const st = applyFrame(initialState(), frame("delta", [pos("a"), pos("b"), pos("a")]), 1);
    expect(st.positions.size).toBe(2);
  });

  it("keys health by scope plus run or provider", () => {
    const h = (data: Record<string, unknown>) => msg("health", T(0), data);
    const st = applyFrame(
      initialState(),
      frame("delta", [
        h({ scope: "web", sources: [] }),
        h({ scope: "run", run_id: "r1" }),
        h({ scope: "run", run_id: "r2" }),
        h({ scope: "api_calls", month: "2026-10", provider: "p", calls: 3 }),
        h({ scope: "api_calls", month: "2026-11", provider: "p", calls: 1 }),
        h({ scope: "api_calls", provider: "p", calls: 1 }), // no month: malformed
        h({ scope: "api", provider: "p" }), // old scope: unknown
        h({ scope: "run" }), // no run_id: malformed
      ]),
      1,
    );
    expect(st.health.size).toBe(5);
    expect(st.dropped).toBe(3);
  });

  it("caps fills, decisions and assets at the most recent", () => {
    const fills = Array.from({ length: MAX_FILLS + 5 }, (_, i) => fill(`f${i}`, i));
    const decisions = Array.from({ length: MAX_DECISIONS + 3 }, (_, i) =>
      msg("decision", T(i), { run_id: "r", intent_id: `i${i}` }),
    );
    const assets = Array.from({ length: MAX_ASSETS + 2 }, (_, i) =>
      msg("asset_tick", T(i), { network: "n", pool_address: `p${i}` }),
    );
    const st = applyFrame(initialState(), frame("snapshot", [...fills, ...decisions, ...assets]), 1);
    expect(st.fills.size).toBe(MAX_FILLS);
    expect(st.fills.has("r\u001ff0")).toBe(false);
    expect(st.fills.has(`r\u001ff${MAX_FILLS + 4}`)).toBe(true);
    expect(st.decisions.size).toBe(MAX_DECISIONS);
    expect(st.assets.size).toBe(MAX_ASSETS);
    expect(st.assets.has("n\u001fp0")).toBe(false);
  });

  it("cap drops oldest by ts even when it arrives last", () => {
    const msgs = Array.from({ length: MAX_FILLS }, (_, i) => fill(`f${i}`, i + 10));
    const st = applyFrame(initialState(), frame("snapshot", [...msgs, fill("old", 0)]), 1);
    expect(st.fills.size).toBe(MAX_FILLS);
    expect(st.fills.has("old")).toBe(false);
  });

  it("unknown kinds and malformed messages count as dropped and never throw", () => {
    const bad = [
      msg("mystery", T(0), {}),
      msg("fill", T(0), {}), // no fill_id
      msg("fill", "not a date", { fill_id: "x" }),
      { kind: "fill", ts: T(0) } as unknown as Message, // no data
      null as unknown as Message,
    ];
    const st = applyFrame(initialState(), frame("delta", bad), 1);
    expect(st.dropped).toBe(5);
    expect(st.fills.size).toBe(0);
  });

  it("works without source or mode on messages", () => {
    const m = { kind: "portfolio", ts: T(0), data: { run_id: "r" } } as unknown as Message;
    const st = applyFrame(initialState(), frame("delta", [m], "live"), 1);
    expect(st.portfolios.size).toBe(1);
    expect(st.mode).toBe("live");
  });

  it("counts valid pipeline events and drops malformed ones", () => {
    const ok = (row: unknown, stage = "risk") => msg("pipeline_event", T(0), { stage, table: "risk_decisions", row_id: row });
    const st = applyFrame(initialState(), frame("delta", [ok(1), ok(2)]), 1);
    expect(st.pipelineCount).toBe(2);
    expect(st.dropped).toBe(0);
    const bad = applyFrame(initialState(), frame("delta", [
      msg("pipeline_event", T(0), {}), ok(null), ok(1, "warp"), ok(Number.NaN), ok(""),
      msg("pipeline_event", T(0), { stage: "risk", row_id: 1 }),
    ]), 1);
    expect(bad.pipelineCount).toBe(0);
    expect(bad.dropped).toBe(6);
    expect(bad.pipelineEvents).toEqual([]);
  });
  it("uses the injected clock for lastFrameAt", () => {
    expect(initialState().lastFrameAt).toBeNull();
    const st = applyFrame(initialState(), frame("delta", []), 12345);
    expect(st.lastFrameAt).toBe(12345);
  });
});

describe("noteDropped", () => {
  it("counts one dropped message without touching the rest", () => {
    const a = initialState();
    const b = noteDropped(a);
    expect(b.dropped).toBe(1);
    expect(a.dropped).toBe(0);
    expect(noteDropped(b).dropped).toBe(2);
  });
});

describe("equity series", () => {
  const pf = (s: number, cash: string, reserved: string, run = "r1") =>
    msg("portfolio", T(s), { run_id: run, cash, reserved, eur_per_quote: null, conversion_at: null, updated_at: T(s) });

  it("adds cash + reserved as exact decimal text per run", () => {
    const st = applyFrame(initialState(), frame("delta", [pf(0, "0.1", "0.2"), pf(1, "1E-7", "1"), pf(0, "5", "5", "r2")]), 1);
    expect(st.equity.get("r1")?.map((p) => p.value)).toEqual(["0.3", "1.0000001"]);
    expect(st.equity.get("r2")?.map((p) => p.value)).toEqual(["10"]);
    expect(st.equity.get("r1")?.[0].ts).toBe(Date.parse(T(0)));
  });

  it("a repeated message with the same ts does not add a point", () => {
    let st = applyFrame(initialState(), frame("delta", [pf(0, "1", "1")]), 1);
    st = applyFrame(st, frame("delta", [pf(0, "1", "1")]), 2);
    expect(st.equity.get("r1")).toHaveLength(1);
  });

  it("ignores an older message and unparsable money", () => {
    let st = applyFrame(initialState(), frame("delta", [pf(5, "1", "1"), pf(1, "9", "9"), pf(6, "x", "1")]), 1);
    expect(st.equity.get("r1")?.map((p) => p.value)).toEqual(["2"]);
  });

  it("keeps at most 500 points, oldest evicted", () => {
    const many = Array.from({ length: MAX_EQUITY_POINTS + 20 }, (_, i) => pf(i, String(i), "0"));
    const st = applyFrame(initialState(), frame("delta", many), 1);
    const series = st.equity.get("r1")!;
    expect(series).toHaveLength(MAX_EQUITY_POINTS);
    expect(series[0].value).toBe("20");
  });

  it("does not mutate the previous series", () => {
    const a = applyFrame(initialState(), frame("delta", [pf(0, "1", "0")]), 1);
    const before = a.equity.get("r1");
    applyFrame(a, frame("delta", [pf(1, "2", "0")]), 2);
    expect(a.equity.get("r1")).toBe(before);
    expect(before).toHaveLength(1);
  });

  it("a snapshot resets the series", () => {
    let st = applyFrame(initialState(), frame("delta", [pf(0, "1", "0"), pf(1, "2", "0")]), 1);
    st = applyFrame(st, frame("snapshot", [pf(2, "3", "0")]), 2);
    expect(st.equity.get("r1")?.map((p) => p.value)).toEqual(["3"]);
  });
});

describe("assetKey", () => {
  it("is the key the assets map uses", () => {
    const data = { network: "solana", pool_address: "P1", name: "x" };
    const st = applyFrame(initialState(), frame("delta", [msg("asset_tick", "2026-10-12T10:00:00Z", data)]), 1);
    expect(st.assets.has(assetKey(data) as string)).toBe(true);
    expect(assetKey({ network: "solana" })).toBeNull();
  });
});

describe("a snapshot with malformed messages", () => {
  it("still applies the well-formed ones and counts the rest as dropped", () => {
    const good = (id: string) => ({
      kind: "portfolio", ts: "2026-10-12T10:00:00Z", source: "x", mode: "demo",
      data: { run_id: id, cash: "1", reserved: "0" },
    });
    const frame = {
      type: "snapshot", mode: "demo",
      messages: [good("r1"), null, 7, { ...good("r2"), data: null }, { ...good("r3"), kind: 1 }, { ...good("r4"), data: [] }, good("r5")],
    };
    expect(isFrame(frame)).toBe(true);
    const st = applyFrame(initialState(), frame as never, Date.parse("2026-10-12T10:00:01Z"));
    expect([...st.portfolios.keys()].sort()).toEqual(["r1", "r5"]);
    expect(st.dropped).toBe(5);
  });
});

describe("pipeline event ring", () => {
  const pe = (row: unknown, s = 0, stage = "execution", table = "fills") =>
    msg("pipeline_event", T(s), { stage, table, row_id: row });

  it("stores the real payload shape", () => {
    const st = applyFrame(initialState(), frame("delta", [pe(7, 3), pe("abc", 4, "sources", "meme_snapshots")]), 1);
    expect(st.pipelineEvents.map(({ stage, table, rowId, ts }) => ({ stage, table, rowId, ts }))).toEqual([
      { stage: "execution", table: "fills", rowId: "7", ts: Date.parse(T(3)) },
      { stage: "sources", table: "meme_snapshots", rowId: "abc", ts: Date.parse(T(4)) },
    ]);
    expect(st.pipelineEvents[1].seq).toBeGreaterThan(st.pipelineEvents[0].seq);
  });

  it("caps at 200 dropping the oldest", () => {
    expect(MAX_PIPELINE_EVENTS).toBe(200);
    const many = Array.from({ length: 250 }, (_, i) => pe(i, i));
    const st = applyFrame(initialState(), frame("delta", many), 1);
    expect(st.pipelineEvents).toHaveLength(200);
    expect(st.pipelineEvents[0].rowId).toBe("50");
    expect(st.pipelineEvents[199].rowId).toBe("249");
    expect(st.pipelineCount).toBe(250);
    const more = applyFrame(st, frame("delta", [pe(250, 250)]), 2);
    expect(more.pipelineEvents[0].rowId).toBe("51");
  });

  it("is idempotent on stage+table+row_id and does not bump seq", () => {
    const a = applyFrame(initialState(), frame("delta", [pe(1)]), 1);
    const b = applyFrame(a, frame("delta", [pe(1, 5)]), 2);
    expect(b.pipelineEvents).toEqual(a.pipelineEvents);
    expect(b.seq).toBe(a.seq);
    expect(b.pipelineCount).toBe(2);
    const c = applyFrame(b, frame("delta", [pe(1, 5, "risk"), pe(1, 5, "execution", "meme_trades")]), 3);
    expect(c.pipelineEvents).toHaveLength(3);
  });

  it("a snapshot clears it, resets counters and keeps its own pulses out of the ring", () => {
    const a = applyFrame(initialState(), frame("delta", [pe(1), pe(2)]), 1);
    expect(a.pipelineCount).toBe(2);
    const b = applyFrame(a, frame("snapshot", [pe(3)]), 2);
    expect(b.pipelineEvents).toEqual([]);
    expect(b.seq).toBe(0);
    expect(b.pipelineCount).toBe(1); // counted, as before, but past pulses must not animate
    expect(applyFrame(a, frame("snapshot", []), 2).pipelineEvents).toEqual([]);
  });

  it("a snapshot with 50 pipeline events leaves the ring empty; a later delta appends with seq from the reset", () => {
    const snap = applyFrame(initialState(), frame("snapshot", Array.from({ length: 50 }, (_, i) => pe(i, i))), 1);
    expect(snap.pipelineEvents).toEqual([]);
    const d = applyFrame(snap, frame("delta", [pe(99, 60)]), 2);
    expect(d.pipelineEvents.map((e) => [e.rowId, e.seq])).toEqual([["99", 1]]);
  });

  it("epoch starts at 0, +1 per snapshot, untouched by deltas", () => {
    let st = initialState();
    expect(st.epoch).toBe(0);
    st = applyFrame(st, frame("delta", [pe(1)]), 1);
    expect(st.epoch).toBe(0);
    st = applyFrame(st, frame("snapshot", []), 2);
    expect(st.epoch).toBe(1);
    st = applyFrame(st, frame("delta", [pe(2)]), 3);
    expect(st.epoch).toBe(1);
    st = applyFrame(st, frame("snapshot", []), 4);
    expect(st.epoch).toBe(2);
  });

  it("evicts by arrival order, not by ts", () => {
    const first = pe(0, 100); // arrives first, newest ts
    const rest = Array.from({ length: 199 }, (_, i) => pe(i + 1, i));
    const late = pe(200, -500); // arrives last, oldest ts
    const st = applyFrame(initialState(), frame("delta", [first, ...rest, late]), 1);
    expect(st.pipelineEvents).toHaveLength(200);
    expect(st.pipelineEvents.some((e) => e.rowId === "0")).toBe(false);
    expect(st.pipelineEvents[199].rowId).toBe("200");
  });

  it("the ring is a window: an evicted key arriving again is appended again", () => {
    const st = applyFrame(initialState(), frame("delta", Array.from({ length: 201 }, (_, i) => pe(i, i))), 1);
    expect(st.pipelineEvents.some((e) => e.rowId === "0")).toBe(false);
    const again = applyFrame(st, frame("delta", [pe(0, 300)]), 2);
    expect(again.pipelineEvents[199].rowId).toBe("0");
  });

  it("updates immutably", () => {
    const a = applyFrame(initialState(), frame("delta", [pe(1)]), 1);
    const snapshotOfA = [...a.pipelineEvents];
    const b = applyFrame(a, frame("delta", [pe(2)]), 2);
    expect(a.pipelineEvents).toEqual(snapshotOfA);
    expect(b.pipelineEvents).not.toBe(a.pipelineEvents);
    expect(initialState().pipelineEvents).toEqual([]);
    const same = applyFrame(a, frame("delta", [fill("z")]), 3);
    expect(same.pipelineEvents).toBe(a.pipelineEvents);
  });
});
