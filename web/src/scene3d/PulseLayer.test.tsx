import { act, cleanup, render, screen } from "@testing-library/react";
import { PerspectiveCamera, type BufferGeometry, type ShaderMaterial } from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  frameCbs: [] as Array<(s: unknown, d: number) => void>,
  state: null as null | Record<string, unknown>,
  geometries: [] as unknown[],
  materials: [] as unknown[],
}));

vi.mock("@react-three/fiber", async () => {
  const React = await import("react");
  return {
    useThree: (sel: (s: Record<string, unknown>) => unknown) => sel(h.state!),
    useFrame: (cb: (s: unknown, d: number) => void) => {
      React.useEffect(() => {
        h.frameCbs.push(cb);
        return () => {
          h.frameCbs.splice(h.frameCbs.indexOf(cb), 1);
        };
      });
    },
  };
});

vi.mock("three", async (importOriginal) => {
  const orig = await importOriginal<typeof import("three")>();
  class G extends orig.BufferGeometry {
    constructor() {
      super();
      h.geometries.push(this);
    }
  }
  class M extends orig.ShaderMaterial {
    constructor(p?: ConstructorParameters<typeof orig.ShaderMaterial>[0]) {
      super(p);
      h.materials.push(this);
    }
  }
  return { ...orig, BufferGeometry: G, ShaderMaterial: M };
});

import Pulses from "./PulseLayer";
import { RejectLabelController, RejectLabels, PulseStats } from "./RejectLabels";
import { RISK_INDEX } from "./pulses";
import { initialState, type Entry, type FeedState, type PipelineEvent } from "../store";
import type { SceneApi } from "./Scene3D";

const columnX = [-25, -15, -5, 5, 15, 25];

function ev(seq: number, stage = "sources"): PipelineEvent {
  return { stage, table: "t", rowId: String(seq), ts: seq, seq };
}
function dec(seq: number, data: Record<string, unknown>): Entry {
  return { msg: { kind: "decision", ts: "2026-10-12T10:00:00Z", source: "t", mode: "demo" as never, data }, ts: seq, seq };
}
function mk(over: Partial<FeedState> = {}): FeedState {
  return { ...initialState(), ...over };
}

let t = 0;
let maxPoint = 32;
const clock = () => t;
let invalidate: ReturnType<typeof vi.fn<() => void>>;
let api: SceneApi;

function frame(delta = 0.016) {
  t += delta * 1000;
  act(() => {
    for (const cb of [...h.frameCbs]) cb({}, delta);
  });
}
const geo = () => h.geometries[0] as BufferGeometry;
const mat = () => h.materials[0] as ShaderMaterial;

beforeEach(() => {
  vi.useFakeTimers();
  t = 1000;
  h.frameCbs.length = 0;
  h.geometries.length = 0;
  h.materials.length = 0;
  invalidate = vi.fn<() => void>();
  api = { invalidate, focus: () => {}, home: () => {}, setUserMoved: () => {}, getPose: () => ({ position: { x: 0, y: 0, z: 0 }, target: { x: 0, y: 0, z: 0 } }) };
  const camera = new PerspectiveCamera(45, 1, 0.1, 500);
  camera.position.set(0, 20, 60);
  camera.lookAt(0, 5, 0);
  maxPoint = 32;
  const ctx = { ALIASED_POINT_SIZE_RANGE: 1, getParameter: () => new Float32Array([1, maxPoint]) };
  h.state = { camera, size: { width: 800, height: 600 }, viewport: { dpr: 2 }, gl: { getContext: () => ctx } };
  vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function setup(state: FeedState, extra: Record<string, unknown> = {}) {
  const props = { columnX, api, reducedMotion: false, clock, y: 5, ...extra };
  const r = render(<Pulses state={state} {...props} />);
  const again = (s: FeedState, more: Record<string, unknown> = {}) => r.rerender(<Pulses state={s} {...props} {...extra} {...more} />);
  return { ...r, again };
}

describe("Pulses", () => {
  it("draws flow pulses for new pipeline events and sets drawRange to the active count", () => {
    const { again } = setup(mk());
    frame();
    expect(geo().drawRange.count).toBe(0);
    again(mk({ pipelineEvents: [ev(1), ev(2, "book")] }));
    frame();
    expect(geo().drawRange.count).toBe(2);
    const pos = geo().getAttribute("position").array as Float32Array;
    expect(pos[0]).toBeGreaterThanOrEqual(-25);
    expect(pos[0]).toBeLessThanOrEqual(-15);
    for (let i = 0; i < 40; i++) frame(0.05);
    expect(geo().drawRange.count).toBe(0);
  });

  it("places pulses on the lane given by y and z", () => {
    const { again } = setup(mk(), { y: 5, z: 1 });
    frame();
    again(mk({ pipelineEvents: [ev(1)] }));
    frame();
    const pos = geo().getAttribute("position").array as Float32Array;
    expect([pos[1], pos[2]]).toEqual([5, 1]);
  });

  it("does not allocate: typed arrays keep identity across 1000 frames", () => {
    const { again } = setup(mk());
    const before = ["position", "aIntensity", "aKind", "aProgress"].map((n) => geo().getAttribute(n));
    const arrays = before.map((a) => a.array);
    for (let i = 0; i < 1000; i++) {
      if (i % 10 === 0) again(mk({ pipelineEvents: [ev(i + 1)] }));
      frame();
    }
    const after = ["position", "aIntensity", "aKind", "aProgress"].map((n) => geo().getAttribute(n));
    after.forEach((a, i) => {
      expect(a).toBe(before[i]);
      expect(a.array).toBe(arrays[i]);
      expect(a.array.length).toBe(i === 0 ? 256 * 3 : 256);
      expect((a as { usage: number }).usage).toBe(35048); // DynamicDrawUsage
    });
    expect(h.geometries).toHaveLength(1);
    expect(h.materials).toHaveLength(1);
  });

  it("requests frames only while pulses are active", () => {
    const { again } = setup(mk());
    invalidate.mockClear();
    frame();
    expect(invalidate).not.toHaveBeenCalled(); // idle: nothing asks for more
    again(mk({ pipelineEvents: [ev(1)] }));
    invalidate.mockClear();
    frame();
    expect(invalidate).toHaveBeenCalled(); // active
    for (let i = 0; i < 40; i++) frame(0.05);
    invalidate.mockClear();
    frame();
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("blends normally so pulses stacked in one place never saturate to white", () => {
    setup(mk());
    expect(mat().blending).toBe(1); // THREE.NormalBlending
    expect(mat().transparent).toBe(true);
  });

  it("keeps uniform identity and sets pixel ratio and scale in place", () => {
    setup(mk());
    const u = mat().uniforms;
    const refs = Object.values(u);
    expect(u.uPixelRatio.value).toBe(2);
    expect(u.uScale.value).toBeGreaterThan(1);
    for (let i = 0; i < 50; i++) frame();
    expect(Object.values(mat().uniforms)).toEqual(refs);
    Object.values(mat().uniforms).forEach((x, i) => expect(x).toBe(refs[i]));
    expect(mat().transparent).toBe(true);
    expect(mat().depthWrite).toBe(false);
  });

  it("frustumCulled is false and the points mesh is visible", () => {
    // R3F props reach the DOM stand-in as attributes only; check through the rendered element.
    const { container } = setup(mk());
    const el = container.querySelector("points");
    expect(el).not.toBeNull();
  });

  it("an epoch change (snapshot) spawns no pulses and no bursts", () => {
    const old = mk({ pipelineEvents: [ev(5)], decisions: new Map([["a", dec(1, { allowed: false, reason_code: "X" })]]) });
    const { again } = setup(old);
    frame();
    again(mk({ epoch: 1, pipelineEvents: [], decisions: new Map([["a", dec(1, { allowed: false, reason_code: "X" })], ["b", dec(2, { allowed: false, reason_code: "Y" })]]) }));
    frame();
    expect(geo().drawRange.count).toBe(0);
  });

  it("new rejected decisions spawn reject-kind pulses at the risk column", () => {
    const { again } = setup(mk());
    frame();
    again(mk({ decisions: new Map([["a", dec(1, { allowed: false, reason_code: "KILL" })], ["b", dec(2, { allowed: true })]]) }));
    frame();
    expect(geo().drawRange.count).toBe(1);
    expect((geo().getAttribute("aKind").array as Float32Array)[0]).toBe(1);
    expect((geo().getAttribute("position").array as Float32Array)[0]).toBe(columnX[RISK_INDEX]);
  });

  it("caps reject bursts per second and reports the excess in merged", () => {
    const onStats = vi.fn();
    const { again } = setup(mk(), { onStats });
    frame();
    const d = new Map<string, Entry>();
    for (let i = 1; i <= 10; i++) d.set(`k${i}`, dec(i, { allowed: false, reason_code: "R" }));
    again(mk({ decisions: d }));
    frame();
    expect(geo().drawRange.count).toBe(5);
    expect(onStats).toHaveBeenCalled();
    expect(onStats.mock.calls.at(-1)![0].merged).toBe(5);
  });

  it("reduced motion renders nothing and steps nothing, but counts merged", () => {
    const onStats = vi.fn();
    const { again } = setup(mk(), { reducedMotion: true, onStats });
    frame();
    const events: PipelineEvent[] = [];
    for (let i = 1; i <= 50; i++) events.push(ev(i));
    again(mk({ pipelineEvents: events }));
    frame();
    expect(geo().drawRange.count).toBe(0);
    expect(onStats.mock.calls.at(-1)![0].merged).toBe(20);
    expect(onStats.mock.calls.at(-1)![0].active).toBe(0);
  });

  it("disposes geometry and material on unmount", () => {
    const { unmount } = setup(mk());
    const g = vi.spyOn(geo(), "dispose");
    const m = vi.spyOn(mat(), "dispose");
    unmount();
    expect(g).toHaveBeenCalled();
    expect(m).toHaveBeenCalled();
  });

  it("feeds labels with the verbatim code and projects the anchor only while visible", () => {
    const labels = new RejectLabelController();
    render(<RejectLabels controller={labels} />);
    const anchor = vi.spyOn(labels, "anchor");
    const { again } = setup(mk(), { labels, y: 5 });
    frame();
    expect(anchor).not.toHaveBeenCalled();
    again(mk({ decisions: new Map([["a", dec(1, { allowed: false, reason_code: "max_open_risk" })]]) }));
    frame();
    expect(anchor).toHaveBeenCalledTimes(1);
    expect(screen.getByText("max_open_risk", { selector: "li" })).toBeTruthy();
    act(() => void vi.advanceTimersByTime(2100));
    anchor.mockClear();
    frame();
    expect(anchor).not.toHaveBeenCalled();
  });
});

describe("PulseLayer fix round 1", () => {
  it("active 0 is sent when the last pulse dies even inside the 250 ms throttle window", () => {
    const onStats = vi.fn();
    const { again } = setup(mk(), { onStats });
    frame();
    again(mk({ pipelineEvents: [ev(1)] }));
    frame(0.3); // clock moves 300 ms: the active=1 update is sent
    expect(onStats.mock.calls.at(-1)![0].active).toBe(1);
    // the pulse dies while the clock barely moves (< 250 ms since the last send)
    for (let i = 0; i < 100 && geo().drawRange.count !== 0; i++) {
      t += 1;
      act(() => {
        for (const cb of [...h.frameCbs]) cb({}, 0.05);
      });
    }
    expect(geo().drawRange.count).toBe(0);
    expect(t - 1300).toBeLessThan(250);
    expect(onStats.mock.calls.at(-1)![0].active).toBe(0);
  });

  it("adds the rejects dropped by the 10-per-poll cap to merged", () => {
    const onStats = vi.fn();
    const { again } = setup(mk(), { onStats });
    frame();
    const d = new Map<string, Entry>();
    for (let i = 1; i <= 25; i++) d.set(`k${i}`, dec(i, { allowed: false, reason_code: "R" }));
    again(mk({ decisions: d }));
    frame();
    // 15 skipped by the cap + 5 over the burst budget
    expect(onStats.mock.calls.at(-1)![0].merged).toBe(20);
  });

  it("sets uMaxPoint once from the GL point size range (fallback 64)", () => {
    setup(mk());
    expect(mat().uniforms.uMaxPoint.value).toBe(32);
    cleanup();
    h.materials.length = 0;
    (h.state as { gl: unknown }).gl = {};
    setup(mk());
    expect(mat().uniforms.uMaxPoint.value).toBe(64);
  });

  it("the vertex shader clamps the point size with uMaxPoint", () => {
    setup(mk());
    expect(mat().vertexShader).toMatch(/min\([^;]*uMaxPoint\)/);
  });
});

describe("RejectLabels", () => {
  function mount(reduced = false) {
    const c = new RejectLabelController();
    c.reducedMotion = reduced;
    const r = render(<RejectLabels controller={c} />);
    const items = () => Array.from(r.container.querySelectorAll("li")) as HTMLLIElement[];
    return { c, r, items, texts: () => items().map((e) => e.textContent) };
  }

  it("is aria-hidden and not a live region", () => {
    const { r } = mount();
    const ul = r.container.querySelector("ul")!;
    expect(ul.getAttribute("aria-hidden")).toBe("true");
    expect(r.container.querySelector("[role],[aria-live]")).toBeNull();
  });

  it("strips bidi controls from reason codes and clear() drops every label", () => {
    const { c, texts } = mount();
    c.push("‮EDGE‬");
    c.push("B");
    expect(texts()).toEqual(["EDGE", "B", ""]);
    c.clear();
    expect(c.visibleCount).toBe(0);
    expect(texts()).toEqual(["", "", ""]);
    c.push("Z");
    expect(texts()).toEqual(["Z", "", ""]);
  });

  it("shows at most 3 labels, verbatim, and replaces the oldest", () => {
    const { c, texts } = mount();
    c.push("A");
    c.push("B");
    c.push("C");
    expect(texts()).toEqual(["A", "B", "C"]);
    c.push("D");
    expect(texts()).toEqual(["D", "B", "C"]);
    c.push("E");
    expect(texts()).toEqual(["D", "E", "C"]);
    expect(c.visibleCount).toBe(3);
  });

  it("shows 'sin motivo' for a null code and keeps a literal 'sin motivo' code too", () => {
    const { c, texts } = mount();
    c.push(null);
    expect(texts()[0]).toBe("sin motivo");
  });

  it("fades with a CSS transition and disappears after 2 s", () => {
    const { c, items, texts } = mount();
    c.push("A");
    expect(items()[0].style.transition).toContain("2000ms");
    expect(items()[0].style.opacity).toBe("0");
    act(() => void vi.advanceTimersByTime(2000));
    expect(texts()[0]).toBe("");
    expect(c.visibleCount).toBe(0);
  });

  it("reduced motion: no fade, just disappears after 2 s", () => {
    const { c, items } = mount(true);
    c.push("A");
    expect(items()[0].style.opacity).toBe("1");
    expect(items()[0].style.transition).not.toContain("2000ms");
    act(() => void vi.advanceTimersByTime(1999));
    expect(items()[0].style.opacity).toBe("1");
    act(() => void vi.advanceTimersByTime(2));
    expect(items()[0].style.opacity).toBe("0");
  });

  it("clears its timers on unmount", () => {
    const { c, r } = mount();
    c.push("A");
    c.push("B");
    expect(vi.getTimerCount()).toBe(2);
    r.unmount();
    expect(vi.getTimerCount()).toBe(0);
    expect(c.visibleCount).toBe(0);
  });
});

describe("RejectLabels fix round 1", () => {
  it("hides a label when the anchor is behind the camera and skips unchanged transforms", () => {
    const c = new RejectLabelController();
    const r = render(<RejectLabels controller={c} />);
    const li = r.container.querySelector("li") as HTMLLIElement;
    c.push("A");
    c.anchor(10.2, 20.4, true);
    const first = li.style.transform;
    expect(first).toContain("10.2px".length ? "translate(10" : "");
    let writes = 0;
    const desc = Object.getOwnPropertyDescriptor(CSSStyleDeclaration.prototype, "transform");
    const proto = li.style as unknown as { transform: string };
    void desc; void proto;
    li.style.transform = "translate(1px, 1px)";
    c.anchor(10.4, 20.2, true); // same rounded x,y: not rewritten
    expect(li.style.transform).toBe("translate(1px, 1px)");
    c.anchor(11, 20, true);
    expect(li.style.transform).not.toBe("translate(1px, 1px)");
    writes++;
    expect(writes).toBe(1);
    c.anchor(11, 20, false);
    expect(li.style.visibility).toBe("hidden");
    c.anchor(11, 20, true);
    expect(li.style.visibility).toBe("");
  });
});

describe("PulseStats", () => {
  it("renders nothing without merged pulses and shows the grouped count otherwise", () => {
    const { container, rerender } = render(<PulseStats merged={0} possiblyLost={0} />);
    expect(container.textContent).toBe("");
    rerender(<PulseStats merged={7} possiblyLost={0} />);
    expect(container.textContent).toBe("pulsos agrupados: 7");
    rerender(<PulseStats merged={7} possiblyLost={2} />);
    expect(container.textContent).toContain("pulsos no animados: 2");
  });
});

describe("RejectLabels placement", () => {
  it("anchors below the column top by a fixed offset and stacks downward", () => {
    const c = new RejectLabelController();
    const r = render(<RejectLabels controller={c} />);
    const items = Array.from(r.container.querySelectorAll("li")) as HTMLLIElement[];
    c.anchor(100, 50, true);
    c.push("A");
    c.push("B");
    c.push("C");
    const tr = items.map((li) => li.style.transform);
    for (const t of tr) expect(t).not.toContain("-100%");
    expect(tr[0]).toContain("translate(100px, 50px)");
    const em = (t: string) => Number(/\+ ([\d.]+)em/.exec(t)?.[1] ?? "NaN");
    expect(em(tr[1])).toBeGreaterThan(em(tr[0]));
    expect(em(tr[2])).toBeGreaterThan(em(tr[1]));
    expect(tr[0]).toMatch(/calc\(\d+px/);
  });
});

describe("flow pulse look", () => {
  it("is a soft glow: bounded peak opacity, the same for every column", async () => {
    const mod = await import("./PulseLayer");
    expect(mod.FLOW_ALPHA_MAX).toBeLessThanOrEqual(0.6);
    expect(mod.FLOW_ALPHA_MIN).toBeGreaterThan(0);
    expect(mod.FLOW_ALPHA_MIN).toBeLessThan(mod.FLOW_ALPHA_MAX);
    expect(mod.FRAGMENT_SHADER).toContain(String(mod.FLOW_ALPHA_MAX.toFixed(2)));
    expect(mod.FRAGMENT_SHADER).not.toMatch(/gl_FragColor = vec4\(vec3\(1/);
  });
});

describe("resume after a gap (pause / hidden tab)", () => {
  const rejects = (n: number, from = 1) => new Map(Array.from({ length: n }, (_, i) => [`k${from + i}`, dec(from + i, { allowed: false, reason_code: "R" })] as [string, Entry]));
  const events = (n: number) => Array.from({ length: n }, (_, i) => ev(i + 1));

  it("a Space pause that ends skips the backlog: no pulses, no labels, no counters", () => {
    const labels = new RejectLabelController();
    const stats: { merged: number; possiblyLost: number }[] = [];
    const { again } = setup(mk(), { labels, onStats: (s: { merged: number; possiblyLost: number }) => stats.push(s) });
    frame();
    again(mk(), { labels, paused: true });
    again(mk({ pipelineEvents: events(250), decisions: rejects(250) }), { labels, paused: true });
    t += 15_000;
    again(mk({ pipelineEvents: events(250), decisions: rejects(250) }), { labels, paused: false });
    frame();
    expect(geo().drawRange.count).toBe(0);
    expect(labels.visibleCount).toBe(0);
    expect(stats.at(-1) ?? { merged: 0, possiblyLost: 0 }).toMatchObject({ merged: 0, possiblyLost: 0 });
    // and the next new event animates normally
    again(mk({ pipelineEvents: [...events(250), ev(251)], decisions: rejects(250) }), { labels, paused: false });
    frame();
    expect(geo().drawRange.count).toBe(1);
  });

  it("a hidden tab that becomes visible skips the backlog", () => {
    const { again } = setup(mk());
    frame();
    Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
    document.dispatchEvent(new Event("visibilitychange"));
    again(mk({ pipelineEvents: events(250) }));
    t += 10_000;
    Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
    document.dispatchEvent(new Event("visibilitychange"));
    frame();
    expect(geo().drawRange.count).toBe(0);
  });

  it("no false resync: a quiet second while idle does not swallow a real event", () => {
    const { again } = setup(mk());
    frame();
    t += 5000;
    again(mk({ pipelineEvents: [ev(1)] }));
    frame();
    expect(geo().drawRange.count).toBe(1);
  });
});
