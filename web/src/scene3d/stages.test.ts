import { describe, expect, it } from "vitest";
import { STALE_AFTER_MS } from "../derive";
import { applyFrame, assetKey, initialState, type Entry } from "../store";
import { assetStage, assetStages, STAGE_LABELS, STAGE_NOTE, STAGE_WINDOW_MS, STAGES } from "./stages";

const NOW = Date.parse("2026-10-12T10:00:00Z");
const iso = (agoMs: number) => new Date(NOW - agoMs).toISOString();
let seq = 0;
const entry = (kind: string, agoMs: number, data: Record<string, unknown>): Entry => ({
  msg: { kind, ts: iso(agoMs), source: "t", mode: "demo", data }, ts: NOW - agoMs, seq: ++seq,
});
const decision = (market: string, allowed: unknown, agoMs: number, reason: string | null = "NET_EDGE_TOO_LOW") =>
  entry("decision", agoMs, { run_id: "r", intent_id: `${market}-${agoMs}-${seq}`, market_id: market, allowed, reason_code: reason });
const fill = (market: string, agoMs: number) => entry("fill", agoMs, { run_id: "r", fill_id: `f${seq}`, market_id: market });
const trade = (pool: string, agoMs: number) => entry("fill", agoMs, { run_id: "r", trade_id: `t${seq}`, pool_address: pool });
const position = (market: string, qty: string | undefined = "10", token = market) =>
  entry("position", 1000, { run_id: "r", market_id: market, token_id: token, quantity: qty });
const run = (pool: string, o: { d?: Entry[]; f?: Entry[]; p?: Entry[]; tickTs?: number | null } = {}) =>
  assetStage({ poolAddress: pool, decisions: o.d ?? [], fills: o.f ?? [], positions: o.p ?? [], now: NOW, tickTs: o.tickTs === undefined ? NOW - 1000 : o.tickTs });

const tradeS = (pool: string, agoMs: number, status: unknown, reason?: unknown) =>
  entry("fill", agoMs, { run_id: "r", trade_id: `t${seq}`, pool_address: pool, status, reason });

describe("meme trade status", () => {
  it("filled counts as execution", () => {
    expect(run("a", { f: [tradeS("a", 1000, "filled")] }).stage).toBe("execution");
  });
  it("rejected is risk activity with the reason verbatim, not execution", () => {
    expect(run("a", { f: [tradeS("a", 1000, "rejected", "no_liquidity")] })).toMatchObject({ stage: "risk", rejected: true, reasonCode: "no_liquidity" });
    expect(run("a", { f: [tradeS("a", 1000, "rejected")] })).toMatchObject({ stage: "risk", rejected: true, reasonCode: null });
  });
  it("marked is ignored for the stage", () => {
    expect(run("a", { f: [tradeS("a", 1000, "marked")] }).stage).toBe("sources");
  });
  it("a recent rejected trade after an accepted decision wins; an older one loses", () => {
    expect(run("a", { d: [decision("a", true, 5000)], f: [tradeS("a", 1000, "rejected", "X")] })).toMatchObject({ rejected: true, reasonCode: "X" });
    expect(run("a", { d: [decision("a", true, 1000)], f: [tradeS("a", 5000, "rejected", "X")] }).rejected).toBe(false);
  });
  it("a filled trade still beats a rejected one (most advanced stage)", () => {
    expect(run("a", { f: [tradeS("a", 1000, "rejected", "X"), tradeS("a", 2000, "filled")] }).stage).toBe("execution");
  });
});

describe("stage catalogue", () => {
  it("uses the server's stage names with Spanish labels", () => {
    expect(STAGES).toEqual(["sources", "book", "strategy", "risk", "execution", "ledger"]);
    expect(STAGE_LABELS.execution).toBe("Ejecución");
    expect(STAGE_NOTE.book).toBe("sin dato por asset");
    expect(STAGE_NOTE.strategy).toBe("sin dato por asset");
    expect(STAGE_NOTE.risk).toBeUndefined();
  });
});

describe("assetStage", () => {
  it("is sources with no evidence", () => {
    expect(run("a")).toEqual({ stage: "sources", rejected: false, reasonCode: null, stale: false, lastEventTs: null });
  });
  it("is risk with a recent decision, rejection verbatim", () => {
    const s = run("a", { d: [decision("a", false, 5000, "WEIRD_Code")] });
    expect(s).toMatchObject({ stage: "risk", rejected: true, reasonCode: "WEIRD_Code", lastEventTs: NOW - 5000 });
  });
  it("an accepted decision is risk without rejection", () => {
    expect(run("a", { d: [decision("a", true, 5000)] })).toMatchObject({ stage: "risk", rejected: false, reasonCode: null });
  });
  it("uses the latest recent decision", () => {
    expect(run("a", { d: [decision("a", false, 30_000), decision("a", true, 2000)] }).rejected).toBe(false);
    expect(run("a", { d: [decision("a", true, 30_000), decision("a", false, 2000)] }).rejected).toBe(true);
  });
  it("allowed non-boolean or missing is neither accepted nor rejected", () => {
    for (const allowed of ["false", 0, null, undefined]) {
      expect(run("a", { d: [decision("a", allowed, 1000)] })).toMatchObject({ stage: "risk", rejected: false, reasonCode: null });
    }
  });
  it("a rejection without reason keeps reasonCode null", () => {
    expect(run("a", { d: [decision("a", false, 1000, null)] })).toMatchObject({ rejected: true, reasonCode: null });
  });
  it("is execution with a recent fill or meme trade", () => {
    expect(run("a", { f: [fill("a", 3000)] }).stage).toBe("execution");
    expect(run("a", { f: [trade("a", 3000)] }).stage).toBe("execution");
  });
  it("is ledger with an open position", () => {
    expect(run("a", { p: [position("a")] }).stage).toBe("ledger");
    expect(run("a", { p: [position("x", "10", "a")] }).stage).toBe("ledger"); // by token_id
  });
  it("a closed position does not count; an unparseable or absent quantity does", () => {
    expect(run("a", { p: [position("a", "0")] }).stage).toBe("sources");
    expect(run("a", { p: [position("a", "0.000")] }).stage).toBe("sources");
    expect(run("a", { p: [position("a", "oops")] }).stage).toBe("ledger");
    expect(run("a", { p: [position("a", undefined)] }).stage).toBe("ledger");
  });
  it("the most advanced stage wins", () => {
    const d = [decision("a", false, 1000)];
    const f = [fill("a", 1000)];
    expect(run("a", { d, f }).stage).toBe("execution");
    expect(run("a", { d, f, p: [position("a")] }).stage).toBe("ledger");
    expect(run("a", { d, p: [position("a")] }).stage).toBe("ledger");
  });
  it("the recency window is exclusive: exactly 60 000 ms is not recent", () => {
    expect(STAGE_WINDOW_MS).toBe(60_000);
    expect(run("a", { d: [decision("a", true, STAGE_WINDOW_MS)] }).stage).toBe("risk");
    expect(run("a", { d: [decision("a", true, STAGE_WINDOW_MS + 1)] }).stage).toBe("sources");
    expect(run("a", { f: [fill("a", STAGE_WINDOW_MS)] }).stage).toBe("execution");
    expect(run("a", { f: [fill("a", STAGE_WINDOW_MS + 1)] }).stage).toBe("sources");
  });
  it("a non-finite now is never recent", () => {
    for (const now of [Number.NaN, Infinity]) {
      const s = assetStage({ poolAddress: "a", decisions: [decision("a", true, 1)], fills: [fill("a", 1)], positions: [], now, tickTs: NOW });
      expect(s.stage).toBe("sources");
    }
  });
  it("lastEventTs keeps old events even when not recent", () => {
    expect(run("a", { d: [decision("a", true, 90_000)] })).toMatchObject({ stage: "sources", lastEventTs: NOW - 90_000 });
  });
  it("other markets do not leak in", () => {
    expect(run("a", { d: [decision("b", true, 1)], f: [fill("b", 1)], p: [position("b")] }).stage).toBe("sources");
  });
  it("stale uses the tick age with the strict STALE_AFTER_MS boundary; no tick is stale", () => {
    expect(run("a", { tickTs: NOW - STALE_AFTER_MS }).stale).toBe(false);
    expect(run("a", { tickTs: NOW - STALE_AFTER_MS - 1 }).stale).toBe(true);
    expect(run("a", { tickTs: null }).stale).toBe(true);
  });
});

describe("assetStages (batch)", () => {
  const tick = (network: string, pool: string, agoMs = 1000) => ({
    kind: "asset_tick", ts: iso(agoMs), source: "t", mode: "demo", data: { network, pool_address: pool, name: pool },
  });
  const state = (msgs: unknown[]) => applyFrame(initialState(), { type: "delta", mode: "demo", messages: msgs } as never, NOW);
  const key = (network: string, pool: string) => assetKey({ network, pool_address: pool }) as string;

  it("keys by network+pool and matches single-asset results", () => {
    const st = state([
      tick("solana", "a"), tick("solana", "b", STALE_AFTER_MS + 1), tick("solana", "c"),
      { kind: "decision", ts: iso(1000), source: "t", mode: "demo", data: { run_id: "r", intent_id: "1", market_id: "a", allowed: false, reason_code: "X" } },
      { kind: "fill", ts: iso(1000), source: "t", mode: "demo", data: { run_id: "r", fill_id: "f", market_id: "b" } },
    ]);
    const out = assetStages(st, NOW);
    expect(out.get(key("solana", "a"))).toMatchObject({ stage: "risk", rejected: true, reasonCode: "X", stale: false });
    expect(out.get(key("solana", "b"))).toMatchObject({ stage: "execution", stale: true });
    expect(out.get(key("solana", "c"))?.stage).toBe("sources");
    expect(out.size).toBe(3);
  });

  it("documented: networks sharing a pool_address share a stage (messages carry no network)", () => {
    const st = state([
      tick("solana", "dup"), tick("base", "dup"),
      { kind: "decision", ts: iso(1000), source: "t", mode: "demo", data: { run_id: "r", intent_id: "1", market_id: "dup", allowed: true } },
    ]);
    const out = assetStages(st, NOW);
    expect(out.get(key("solana", "dup"))?.stage).toBe("risk");
    expect(out.get(key("base", "dup"))?.stage).toBe("risk");
    expect(out.size).toBe(2); // still two distinct assets
  });

  it("handles 300 assets x 2000 decisions in one fast pass", () => {
    const msgs: unknown[] = [];
    for (let i = 0; i < 300; i++) msgs.push(tick("solana", `p${i}`));
    for (let i = 0; i < 2000; i++) {
      msgs.push({ kind: "decision", ts: iso(1000 + i), source: "t", mode: "demo", data: { run_id: "r", intent_id: `i${i}`, market_id: `p${i % 300}`, allowed: i % 2 === 0, reason_code: "R" } });
    }
    const st = state(msgs);
    expect(st.decisions.size).toBe(2000);
    assetStages(st, NOW); // warm up
    const t0 = performance.now();
    const out = assetStages(st, NOW);
    const ms = performance.now() - t0;
    console.log(`assetStages 300x2000: ${ms.toFixed(2)} ms`);
    expect(out.size).toBe(300);
    expect(ms).toBeLessThan(20);
  });
});
