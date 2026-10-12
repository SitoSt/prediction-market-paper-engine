import { describe, expect, it } from "vitest";
import { isFrame } from "./wire";

const msg = { kind: "portfolio", ts: "2026-10-12T10:00:00Z", source: "x", mode: "demo", data: {} };

describe("isFrame", () => {
  it("accepts a well-formed frame", () => {
    expect(isFrame({ type: "snapshot", mode: "demo", messages: [msg] })).toBe(true);
    expect(isFrame({ type: "delta", mode: "live", messages: [] })).toBe(true);
  });
  it("accepts unknown kinds (the reducer ignores them)", () => {
    expect(isFrame({ type: "delta", mode: "live", messages: [{ ...msg, kind: "future" }] })).toBe(true);
  });
  it("rejects garbage", () => {
    expect(isFrame(null)).toBe(false);
    expect(isFrame(undefined)).toBe(false);
    expect(isFrame("x")).toBe(false);
    expect(isFrame({})).toBe(false);
    expect(isFrame({ type: "snapshot", mode: "demo", messages: "x" })).toBe(false);
    expect(isFrame({ type: "other", mode: "demo", messages: [] })).toBe(false);
    expect(isFrame({ type: "delta", mode: "bogus", messages: [] })).toBe(false);
  });
  it("accepts a frame with malformed messages: the reducer drops them one by one", () => {
    expect(isFrame({ type: "delta", mode: "demo", messages: [null] })).toBe(true);
    expect(isFrame({ type: "delta", mode: "demo", messages: [{ ...msg, kind: 1 }, { ...msg, ts: 5 }, 7, "x"] })).toBe(true);
    expect(isFrame({ type: "delta", mode: "demo", messages: [{ ...msg, data: null }, { ...msg, data: [] }] })).toBe(true);
  });
});
