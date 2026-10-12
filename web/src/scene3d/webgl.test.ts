import { describe, expect, it, vi } from "vitest";
import { hasWebGL, resetWebGLCache } from "./webgl";

const canvasWith = (getContext: (kind: string) => unknown) => (() => ({ getContext }) as unknown as HTMLCanvasElement);

describe("hasWebGL", () => {
  it("is true when a context is available", () => {
    expect(hasWebGL(canvasWith(() => ({})))).toBe(true);
  });
  it("falls back from webgl2 to webgl", () => {
    const asked: string[] = [];
    const ok = hasWebGL(canvasWith((k) => { asked.push(k); return k === "webgl" ? {} : null; }));
    expect(ok).toBe(true);
    expect(asked).toEqual(["webgl2", "webgl"]);
  });
  it("is false when no context is returned", () => {
    expect(hasWebGL(canvasWith(() => null))).toBe(false);
  });
  it("is false when creating the context throws", () => {
    expect(hasWebGL(canvasWith(() => { throw new Error("blocked"); }))).toBe(false);
    expect(hasWebGL(() => { throw new Error("no canvas"); })).toBe(false);
  });
});

describe("hasWebGL probe cleanup", () => {
  it("releases the probe context", () => {
    const lose = vi.fn();
    const gl = { getExtension: (n: string) => (n === "WEBGL_lose_context" ? { loseContext: lose } : null) };
    expect(hasWebGL(canvasWith(() => gl))).toBe(true);
    expect(lose).toHaveBeenCalledTimes(1);
  });
  it("tolerates contexts without the extension or with a throwing one", () => {
    expect(hasWebGL(canvasWith(() => ({})))).toBe(true);
    expect(hasWebGL(canvasWith(() => ({ getExtension: () => { throw new Error("x"); } })))).toBe(true);
  });
  it("caches only the default probe, never an injected one", () => {
    resetWebGLCache();
    const create = vi.fn(canvasWith(() => ({})));
    hasWebGL(create);
    hasWebGL(create);
    expect(create).toHaveBeenCalledTimes(2);
    const orig = document.createElement.bind(document);
    const spy = vi.spyOn(document, "createElement").mockImplementation((t: string) => (t === "canvas" ? ({ getContext: () => ({}) } as unknown as HTMLCanvasElement) : orig(t)));
    hasWebGL();
    hasWebGL();
    expect(spy).toHaveBeenCalledTimes(1);
    spy.mockRestore();
    resetWebGLCache();
  });
});
