import { describe, expect, it } from "vitest";
import { fakeContext } from "./fakeContext";
import { buildTheme, draw, type DrawScene } from "./draw";
import type { SceneItem } from "./scene";

const item = (over: Partial<SceneItem>): SceneItem => ({
  key: "k", network: "n", x: 10, y: 10, r: 6, alpha: 1, status: "watching", flash: 0, label: "l",
  position: false, rejection: null, stale: false, ...over,
});

function scene(items: SceneItem[], ctx: CanvasRenderingContext2D, extra: Partial<DrawScene> = {}): DrawScene {
  const islands = [{ network: "n", cx: 50, cy: 50, radius: 40, count: items.length }];
  return { width: 100, height: 100, dpr: 1, islands, items, selectedKey: null, hoverKey: null, moreText: null, theme: buildTheme(ctx, islands), ...extra };
}

describe("draw", () => {
  it("builds one gradient per island up front and none while drawing", () => {
    const { ctx, calls } = fakeContext();
    const s = scene([item({}), item({ key: "z", x: 30 })], ctx);
    expect(calls.createRadialGradient).toBe(1);
    for (let i = 0; i < 5; i++) draw(ctx, s);
    expect(calls.createRadialGradient).toBe(1);
    expect(calls.createLinearGradient).toBeUndefined();
    expect(calls.fillRect).toBe(5);
  });

  it("outlines each island with a thin faint ring at its radius", () => {
    const { ctx, events } = fakeContext();
    draw(ctx, scene([], ctx));
    const ring = events.find((e) => e.op === "stroke" && e.arc?.[2] === 40)!;
    expect(ring).toBeTruthy();
    expect(ring.lineWidth).toBe(1);
    expect(ring.alpha).toBeLessThan(0.4);
  });

  it("position: halo and core in #0E9F88", () => {
    const { ctx, events } = fakeContext();
    draw(ctx, scene([item({ key: "a", r: 10, position: true })], ctx));
    const teal = events.filter((e) => e.op === "fill" && e.style === "#0E9F88");
    expect(teal.map((e) => e.arc?.[2]).sort((x, y) => (x as number) - (y as number))).toEqual([5.5, 15]); // core r*0.55, halo r+5
    expect(teal.find((e) => e.arc?.[2] === 15)!.alpha).toBeLessThan(0.5);
    expect(teal.find((e) => e.arc?.[2] === 5.5)!.alpha).toBe(1);
  });

  it("rejection: dashed ring in #F0566E, not just a colour", () => {
    const { ctx, events } = fakeContext();
    draw(ctx, scene([item({ key: "a", r: 10, rejection: "X" })], ctx));
    const ring = events.find((e) => e.op === "stroke" && e.style === "#F0566E")!;
    expect(ring.dash).toEqual([3, 3]);
    expect(ring.arc?.[2]).toBe(15);
    // the dash is reset afterwards
    const solid = events.filter((e) => e.op === "stroke" && e !== ring);
    expect(solid.every((e) => e.dash.length === 0)).toBe(true);
  });

  it("stale: hollow, only an outline in the muted colour", () => {
    const { ctx, events } = fakeContext();
    draw(ctx, scene([item({ key: "a", r: 10, stale: true })], ctx));
    const body = events.filter((e) => e.arc?.[2] === 10);
    expect(body).toHaveLength(1);
    expect(body[0]).toMatchObject({ op: "stroke", style: "#7e93a3" });
  });

  it("fresh: filled body", () => {
    const { ctx, events } = fakeContext();
    draw(ctx, scene([item({ key: "a", r: 10 })], ctx));
    expect(events.find((e) => e.arc?.[2] === 10)).toMatchObject({ op: "fill", style: "#c9d4dc" });
  });

  it("selected: solid outer ring", () => {
    const { ctx, events } = fakeContext();
    draw(ctx, scene([item({ key: "a", r: 10 })], ctx, { selectedKey: "a" }));
    const ring = events.find((e) => e.op === "stroke" && e.arc?.[2] === 18)!;
    expect(ring).toMatchObject({ style: "#c9d4dc", lineWidth: 2, dash: [] });
  });

  it("draws bigger nodes first so small ones sit on top", () => {
    const { ctx, events } = fakeContext();
    draw(ctx, scene([item({ key: "big", r: 20 }), item({ key: "small", r: 4, x: 12 })], ctx));
    const radii = events.filter((e) => e.op === "fill" && e.style === "#c9d4dc").map((e) => e.arc?.[2]);
    expect(radii).toEqual([20, 4]);
  });

  it("skips nodes of zero radius (intro) and prints the 'more' note", () => {
    const { ctx, calls } = fakeContext();
    draw(ctx, scene([item({ r: 0 })], ctx, { moreText: "y 5 más" }));
    expect(calls.fillText).toBe(2); // island name + note
  });

  it("scales by the device pixel ratio", () => {
    const { ctx, args } = fakeContext();
    draw(ctx, scene([], ctx, { dpr: 2 }));
    expect(args.setTransform).toEqual([[2, 0, 0, 2, 0, 0]]);
  });

  it("measures a draw pass for 300 nodes", () => {
    const { ctx } = fakeContext();
    const items = Array.from({ length: 300 }, (_, i) => item({ key: `k${i}`, x: i % 100, y: i % 90, position: i % 7 === 0, rejection: i % 11 === 0 ? "X" : null, flash: i % 5 === 0 ? 0.5 : 0 }));
    const s = scene(items, ctx);
    draw(ctx, s);
    const t0 = performance.now();
    for (let i = 0; i < 50; i++) draw(ctx, s);
    const ms = (performance.now() - t0) / 50;
    console.log(`draw(300, fake ctx): ${ms.toFixed(3)} ms`);
    expect(Number.isFinite(ms)).toBe(true); // timing is recorded, not asserted: the fake context is a Proxy
  });
});
