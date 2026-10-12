import { describe, expect, it } from "vitest";
import { decisionState, messageAge, newestFirst, NO_REASON, rejectionCounts, sortAssets, sourceFreshness, STALE_AFTER_MS } from "./derive";
import { compareDecimalText } from "./format";
import type { Entry } from "./store";
import type { Message } from "./wire";

const NOW = Date.parse("2026-10-11T10:00:00Z");
const m = (kind: string, ts: string, data: Record<string, unknown>): Message =>
  ({ kind, ts, source: "t", mode: "demo", data });
const entry = (data: Record<string, unknown>, seq: number, ts = NOW): Entry => ({
  msg: m("asset_tick", new Date(ts).toISOString(), data),
  ts,
  seq,
});

describe("messageAge", () => {
  it("is now minus the message ts and ignores dates in data", () => {
    const msg = m("fill", "2026-10-11T09:59:00Z", { filled_at: "1999-01-01T00:00:00Z" });
    expect(messageAge(msg, NOW)).toBe(60_000);
  });
  it("is null for an invalid ts", () => {
    expect(messageAge(m("fill", "nope", {}), NOW)).toBeNull();
  });
});

describe("sourceFreshness", () => {
  const health = (sources: unknown) => m("health", "2026-10-11T10:00:00Z", { scope: "web", sources });
  it("classifies ok, stale and empty", () => {
    const iso = (ms: number) => new Date(NOW - ms).toISOString();
    const rows = sourceFreshness(
      health([
        { source: "a", state: "ok", last_recorded: iso(1000) },
        { source: "b", state: "ok", last_recorded: iso(STALE_AFTER_MS) },
        { source: "c", state: "ok", last_recorded: iso(STALE_AFTER_MS + 1) },
        { source: "d", state: "missing", last_recorded: null },
        { source: "e", state: "ok", last_recorded: "garbage" },
        { state: "ok" },
      ]),
      NOW,
    );
    expect(rows.map((r) => r.state)).toEqual(["ok", "ok", "stale", "empty", "empty", "empty"]);
    expect(rows[0].ageMs).toBe(1000);
    expect(rows[3].ageMs).toBeNull();
    expect(rows[3].serverState).toBe("missing");
    expect(rows[5].name).toBe("fuente 6");
  });
  it("returns nothing for missing health or sources", () => {
    expect(sourceFreshness(undefined, NOW)).toEqual([]);
    expect(sourceFreshness(health("x"), NOW)).toEqual([]);
  });
  it("exports the threshold", () => expect(STALE_AFTER_MS).toBe(120_000));
});

describe("rejectionCounts", () => {
  const d = (allowed: unknown, reason_code: unknown, seq: number): Entry =>
    ({ msg: m("decision", "2026-10-11T10:00:00Z", { allowed, reason_code }), ts: NOW, seq });
  it("counts only rejections, by frequency, verbatim", () => {
    const out = rejectionCounts([
      d(false, "STALE_FEED", 1),
      d(false, "LOW_EDGE", 2),
      d(false, "LOW_EDGE", 3),
      d(true, "OK", 4),
      d(false, "stale_feed", 6),
    ]);
    expect(out).toEqual([
      { reason: "LOW_EDGE", count: 2 },
      { reason: "STALE_FEED", count: 1 },
      { reason: "stale_feed", count: 1 },
    ]);
  });
  it("counts rejections without a reason in the NO_REASON bucket", () => {
    expect(NO_REASON).toBe("sin motivo");
    const out = rejectionCounts([d(false, null, 1), d(false, "", 2), d(false, undefined, 3), d(false, "X", 4), d(true, null, 5)]);
    expect(out).toEqual([
      { reason: null, count: 3 },
      { reason: "X", count: 1 },
    ]);
  });
  it("does not merge a real reason_code 'sin motivo' with the no-reason bucket", () => {
    const out = rejectionCounts([d(false, "sin motivo", 1), d(false, null, 2), d(false, null, 3)]);
    expect(out).toEqual([
      { reason: null, count: 2 },
      { reason: "sin motivo", count: 1 },
    ]);
  });
  it("breaks ties alphabetically, no-reason last, and ignores non-boolean allowed", () => {
    const out = rejectionCounts([d(false, "B", 1), d(false, null, 2), d(false, "A", 3), d("false", "Z", 4), d(undefined, "Y", 5), d(null, "W", 6)]);
    expect(out).toEqual([
      { reason: "A", count: 1 },
      { reason: "B", count: 1 },
      { reason: null, count: 1 },
    ]);
  });
});

describe("decisionState", () => {
  it("only real booleans are accepted or rejected", () => {
    expect(decisionState({ allowed: true })).toBe("accepted");
    expect(decisionState({ allowed: false })).toBe("rejected");
    for (const v of ["false", "true", 0, 1, null, undefined]) expect(decisionState({ allowed: v })).toBe("unknown");
    expect(decisionState({})).toBe("unknown");
  });
});

describe("newestFirst", () => {
  it("orders by ts then arrival and limits", () => {
    const es = [entry({}, 1, 10), entry({}, 2, 30), entry({}, 3, 30), entry({}, 4, 20)];
    expect(newestFirst(es).map((e) => e.seq)).toEqual([3, 2, 4, 1]);
    expect(newestFirst(es, 2).map((e) => e.seq)).toEqual([3, 2]);
  });
});

describe("compareDecimalText", () => {
  it("handles scientific notation, negatives and different lengths", () => {
    expect(compareDecimalText("1E-7", "0.0000002")).toBeLessThan(0);
    expect(compareDecimalText("1E-7", "0.0000001")).toBe(0);
    expect(compareDecimalText("-5", "-10")).toBeGreaterThan(0);
    expect(compareDecimalText("-0.5", "0.0001")).toBeLessThan(0);
    expect(compareDecimalText("100", "99.99999")).toBeGreaterThan(0);
    expect(compareDecimalText("9", "10")).toBeLessThan(0);
  });
});

describe("sortAssets", () => {
  const rows = [
    entry({ id: "a", price_usd: "1E-7" }, 1),
    entry({ id: "b", price_usd: null }, 2),
    entry({ id: "c", price_usd: "10" }, 3),
    entry({ id: "d", price_usd: "-2" }, 4),
    entry({ id: "e" }, 5),
    entry({ id: "f", price_usd: "10.0" }, 6),
    entry({ id: "g", price_usd: "junk" }, 7),
  ];
  const ids = (es: Entry[]) => es.map((e) => e.msg.data.id);
  it("sorts ascending with missing last, stable", () => {
    expect(ids(sortAssets(rows, "price_usd", "asc"))).toEqual(["d", "a", "c", "f", "b", "e", "g"]);
  });
  it("sorts descending with missing still last, stable", () => {
    expect(ids(sortAssets(rows, "price_usd", "desc"))).toEqual(["c", "f", "a", "d", "b", "e", "g"]);
  });
  it("does not mutate the input", () => {
    const copy = [...rows];
    sortAssets(rows, "price_usd", "asc");
    expect(rows).toEqual(copy);
  });
  it("sorts text fields case-insensitively with missing last in both directions", () => {
    const names = [
      entry({ id: "a", name: "bravo" }, 1),
      entry({ id: "b", name: null }, 2),
      entry({ id: "c", name: "Alpha" }, 3),
      entry({ id: "d", name: "" }, 4),
      entry({ id: "e", name: "alpha" }, 5),
    ];
    expect(ids(sortAssets(names, "name", "asc"))).toEqual(["c", "e", "a", "b", "d"]);
    expect(ids(sortAssets(names, "name", "desc"))).toEqual(["a", "c", "e", "b", "d"]);
  });
  it("sorts by age: ascending is newest message first, ties keep input order", () => {
    const aged = [
      entry({ id: "a" }, 1, NOW - 5000),
      entry({ id: "b" }, 2, NOW - 1000),
      entry({ id: "c" }, 3, NOW - 5000),
    ];
    expect(ids(sortAssets(aged, "age", "asc"))).toEqual(["b", "a", "c"]);
    expect(ids(sortAssets(aged, "age", "desc"))).toEqual(["a", "c", "b"]);
  });
  it("orders text with a collator and an empty name by pool_address", () => {
    const names = [
      entry({ id: "a", name: "Émile", pool_address: "p1" }, 1),
      entry({ id: "b", name: "", pool_address: "Dora" }, 2),
      entry({ id: "c", name: "carlos", pool_address: "p3" }, 3),
      entry({ id: "d", name: "", pool_address: "" }, 4),
      entry({ id: "e", name: "Zed", pool_address: "p5" }, 5),
    ];
    expect(ids(sortAssets(names, "name", "asc"))).toEqual(["c", "b", "a", "e", "d"]);
  });
  it("sorts 5000 assets identically to the old comparator", () => {
    let seed = 7;
    const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
    const pick = ["1E-7", "10", "10.0", "-2", "0.0000123", "123456.789", "junk", "", null, undefined];
    const big = Array.from({ length: 5000 }, (_, i) => {
      const r = rnd();
      const v = r < 0.4 ? pick[Math.floor(rnd() * pick.length)] : (rnd() * 1000).toFixed(Math.floor(rnd() * 9));
      return entry({ id: i, price_usd: v }, i);
    });
    const legacy = (dir: 1 | -1) => {
      const ok = (e: Entry) => compareDecimalText(e.msg.data.price_usd as string, null) < 0;
      const good = big.filter((e) => typeof e.msg.data.price_usd === "string" && ok(e));
      const bad = big.filter((e) => !good.includes(e));
      good.sort((a, b) => dir * compareDecimalText(a.msg.data.price_usd as string, b.msg.data.price_usd as string));
      return [...good, ...bad].map((e) => e.msg.data.id);
    };
    expect(ids(sortAssets(big, "price_usd", "asc"))).toEqual(legacy(1));
    expect(ids(sortAssets(big, "price_usd", "desc"))).toEqual(legacy(-1));
  });
});
