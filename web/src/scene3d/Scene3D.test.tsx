import { act, cleanup, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { PerspectiveCamera, Scene, type Vector3 } from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// jsdom has no WebGL: R3F is replaced by a tiny stand-in with a real three camera.
const h = vi.hoisted(() => {
  return {
    frameCbs: [] as Array<(s: unknown, d: number) => void>,
    canvasProps: [] as Array<Record<string, unknown>>,
    controls: [] as Array<{ target: Vector3; disposed: boolean; enabled: boolean; enableDamping: boolean; listeners: Map<string, Set<() => void>>; updates: number[] }>,
    state: null as null | Record<string, unknown>,
  };
});

vi.mock("@react-three/fiber", async () => {
  const React = await import("react");
  return {
    Canvas: (props: Record<string, unknown> & { children?: React.ReactNode }) => {
      h.canvasProps.push(props);
      return React.createElement("div", { "data-testid": "canvas", "data-frameloop": props.frameloop as string }, props.children as React.ReactNode);
    },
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

vi.mock("three/addons/controls/OrbitControls.js", async () => {
  const { Vector3 } = await import("three");
  class FakeControls {
    disposed = false;
    enabled = true;
    enableDamping = false;
    target = new Vector3();
    listeners = new Map<string, Set<() => void>>();
    updates: number[] = [];
    [k: string]: unknown;
    constructor() {
      h.controls.push(this as never);
    }
    addEventListener(t: string, f: () => void) {
      if (!this.listeners.has(t)) this.listeners.set(t, new Set());
      this.listeners.get(t)!.add(f);
    }
    removeEventListener(t: string, f: () => void) {
      this.listeners.get(t)?.delete(f);
    }
    update(d?: number) {
      this.updates.push(d ?? -1);
      return false;
    }
    dispose() {
      this.disposed = true;
    }
  }
  return { OrbitControls: FakeControls };
});

import { cameraBoundsFor } from "./camera";
import Scene3D, { COLUMN_OPACITY, COLUMN_OPACITY_DIM, GRID_OPACITY, LABEL_LIFT } from "./Scene3D";
import type { SceneApi } from "./Scene3D";

const columnX = [-25, -15, -5, 5, 15, 25];
const extents = { width: 60, depth: 16, height: 10 };
const props = { columnX, extents, reducedMotion: false, onContextLost: () => {} };

function setHidden(v: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => v });
  document.dispatchEvent(new Event("visibilitychange"));
}

let canvasEl: HTMLCanvasElement;
let invalidate: ReturnType<typeof vi.fn>;
const info = { render: { calls: 7 }, memory: { geometries: 3, textures: 0 } };

beforeEach(() => {
  h.frameCbs.length = 0;
  h.canvasProps.length = 0;
  h.controls.length = 0;
  canvasEl = document.createElement("canvas");
  invalidate = vi.fn();
  h.state = { gl: { domElement: canvasEl, info }, camera: new PerspectiveCamera(), scene: new Scene(), invalidate, size: { width: 800, height: 600 } };
  setHidden(false);
  vi.spyOn(console, "error").mockImplementation(() => {}); // lower-case three tags are unknown DOM elements here
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.useRealTimers();
  window.history.replaceState({}, "", "/");
});

describe("Scene3D shell", () => {
  it("renders a demand canvas with the contract props and no lights", () => {
    const { container } = render(<Scene3D {...props} />);
    const p = h.canvasProps[0];
    expect(p.frameloop).toBe("demand");
    expect(p.dpr).toEqual([1, 2]);
    expect(p.gl).toEqual({ antialias: true, powerPreference: "high-performance" });
    expect(container.querySelector("ambientlight, directionallight, pointlight, spotlight, hemispherelight")).toBeNull();
  });

  it("draws six column planes and one lane grid, with the abismo background", () => {
    const { container } = render(<Scene3D {...props} />);
    expect(container.querySelectorAll("mesh[name^='column-']")).toHaveLength(6);
    expect(container.querySelectorAll("lineSegments, linesegments")).toHaveLength(1);
    expect(container.querySelector("color")).not.toBeNull();
  });

  it("reads the background from the --abismo token, with a fallback", () => {
    document.documentElement.style.setProperty("--abismo", "#123456");
    const a = render(<Scene3D {...props} />);
    expect(h.canvasProps.length).toBeGreaterThan(0);
    // The <color args> carries the token value as rendered by the stand-in.
    expect(a.container.querySelector("color")?.getAttribute("args")).toBe("#123456");
    a.unmount();
    document.documentElement.style.removeProperty("--abismo");
    const b = render(<Scene3D {...props} />);
    expect(b.container.querySelector("color")?.getAttribute("args")).toBe("#0F151B");
  });

  it("lists the six stages as an accessible ordered list with the no-asset-data note", () => {
    render(<Scene3D {...props} />);
    const list = screen.getByRole("list", { name: "Etapas del pipeline" });
    expect(list.tagName).toBe("OL");
    const items = list.querySelectorAll("li");
    expect([...items].map((li) => li.querySelector("span")?.textContent)).toEqual(["Fuentes", "Libro", "Estrategia", "Riesgo", "Ejecución", "Ledger"]);
    expect(items[1].textContent).toContain("sin dato por asset");
    expect(items[2].textContent).toContain("sin dato por asset");
    expect(items[0].textContent).not.toContain("sin dato");
  });

  it("projects the labels to screen space when the camera changes", () => {
    render(<Scene3D {...props} />);
    const li = screen.getByRole("list", { name: "Etapas del pipeline" }).querySelectorAll("li")[0];
    expect(li.style.transform).toMatch(/^translate\(-?[\d.]+px, -?[\d.]+px\)/);
    expect(li.style.opacity).toBe("1");
    const before = li.style.transform;
    const c = h.controls[h.controls.length - 1];
    (h.state!.camera as PerspectiveCamera).position.x += 20;
    act(() => c.listeners.get("change")!.forEach((f) => f()));
    expect(li.style.transform).not.toBe(before);
  });
});

describe("label accessibility and projection", () => {
  it("keeps all six stage items in the accessibility tree, also behind the camera", () => {
    render(<Scene3D {...props} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(6);
    const cam = h.state!.camera as PerspectiveCamera;
    cam.position.set(0, 0, -100); // default orientation looks down -Z: every column is now behind it
    const c = h.controls[h.controls.length - 1];
    act(() => c.listeners.get("change")!.forEach((f) => f()));
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(6);
    expect(items[0].style.opacity).toBe("0");
    expect(items[0].style.visibility).not.toBe("hidden");
    expect(items[0].getAttribute("aria-hidden")).toBeNull();
  });

  it("re-projects the labels when the canvas size changes", () => {
    const { rerender } = render(<Scene3D {...props} />);
    const li = screen.getAllByRole("listitem")[5];
    const before = li.style.transform;
    h.state = { ...h.state!, size: { width: 400, height: 300 } };
    rerender(<Scene3D {...props} />);
    expect(li.style.transform).not.toBe(before);
  });
});

describe("controls and camera", () => {
  it("creates orbit controls with damping, no auto-rotate, and limits from camera.ts", () => {
    render(<Scene3D {...props} />);
    const c = h.controls[h.controls.length - 1] as unknown as Record<string, unknown>;
    expect(c.enableDamping).toBe(true);
    expect(c.autoRotate).toBe(false);
    expect(c.minDistance).toBeGreaterThan(0);
    expect(c.maxDistance as number).toBeGreaterThan(c.minDistance as number);
    expect(c.maxPolarAngle as number).toBeLessThan(Math.PI / 2);
  });

  it("turns damping off with reduced motion", () => {
    render(<Scene3D {...props} reducedMotion />);
    expect(h.controls[h.controls.length - 1].enableDamping).toBe(false);
  });

  it("clamps the pan target inside the scene extents and invalidates", () => {
    render(<Scene3D {...props} />);
    const c = h.controls[h.controls.length - 1];
    c.target.set(900, 900, 900);
    invalidate.mockClear();
    act(() => c.listeners.get("change")!.forEach((f) => f()));
    expect(c.target.x).toBeLessThan(100);
    expect(c.target.z).toBeLessThan(30);
    expect(invalidate).toHaveBeenCalled();
  });

  it("exposes focus/home/getPose through onReady, clamped", () => {
    let api: SceneApi | null = null;
    render(<Scene3D {...props} onReady={(a) => (api = a)} />);
    expect(api).not.toBeNull();
    const home = api!.getPose();
    api!.focus({ position: { x: 1e6, y: -1e6, z: 1e6 }, target: { x: 0, y: 0, z: 0 } });
    const p = api!.getPose();
    expect(p.position.y).toBeGreaterThanOrEqual(0.5 - 1e-6);
    expect(Math.hypot(p.position.x, p.position.y, p.position.z)).toBeLessThan(1000);
    api!.home();
    expect(api!.getPose().position.x).toBeCloseTo(home.position.x, 5);
  });

  it("notifies onReady(null) on unmount and keeps far in sync with the bounds", () => {
    const seen: Array<SceneApi | null> = [];
    const { unmount, rerender } = render(<Scene3D {...props} onReady={(a) => seen.push(a)} />);
    expect(seen[seen.length - 1]).not.toBeNull();
    const cam = h.state!.camera as PerspectiveCamera;
    const far1 = cam.far;
    rerender(<Scene3D {...props} columnX={[-50, -30, -10, 10, 30, 50]} onReady={(a) => seen.push(a)} />);
    expect(cam.far).toBeGreaterThan(far1);
    unmount();
    expect(seen[seen.length - 1]).toBeNull();
  });

  it("updates the controls with the frame delta", () => {
    render(<Scene3D {...props} />);
    h.frameCbs.forEach((cb) => cb({}, 0.016));
    expect(h.controls[h.controls.length - 1].updates).toContain(0.016);
  });
});

describe("camera when the bounds change", () => {
  const wide = { width: 60, depth: 60, height: 10 };
  const emit = (c: (typeof h.controls)[number], ev: string) => act(() => c.listeners.get(ev)!.forEach((f) => f()));

  it("follows the new home when the user never moved the camera", () => {
    const { rerender } = render(<Scene3D {...props} />);
    rerender(<Scene3D {...props} extents={wide} />);
    const cam = h.state!.camera as PerspectiveCamera;
    const home = cameraBoundsFor({ columnX, extents: wide }).home;
    expect([cam.position.x, cam.position.y, cam.position.z].map((n) => Math.round(n))).toEqual([home.x, home.y, home.z].map((n) => Math.round(n)));
  });

  it("keeps the user's pose (clamped to the new bounds) once they moved it", () => {
    const { rerender } = render(<Scene3D {...props} />);
    const c = h.controls[h.controls.length - 1];
    const cam = h.state!.camera as PerspectiveCamera;
    emit(c, "start");
    cam.position.set(4, 6, 12);
    c.target.set(2, 1, 0);
    emit(c, "change");
    rerender(<Scene3D {...props} extents={wide} />);
    expect([cam.position.x, cam.position.y, cam.position.z]).toEqual([4, 6, 12]);
    const next = h.controls[h.controls.length - 1];
    expect([next.target.x, next.target.y, next.target.z]).toEqual([2, 1, 0]);
    // a pose beyond the new max distance is pulled in
    emit(next, "start");
    cam.position.set(0, 3000, 0);
    emit(next, "change");
    rerender(<Scene3D {...props} columnX={[-26, -16, -6, 4, 14, 24]} extents={wide} />);
    const b = cameraBoundsFor({ columnX: [-26, -16, -6, 4, 14, 24], extents: wide });
    const t = h.controls[h.controls.length - 1].target;
    expect(Math.hypot(cam.position.x - t.x, cam.position.y - t.y, cam.position.z - t.z)).toBeLessThanOrEqual(b.maxDistance + 1e-6);
  });

  it("home() clears the moved flag so the next bounds change re-homes", () => {
    let api: SceneApi | null = null;
    const { rerender } = render(<Scene3D {...props} onReady={(a) => (api = a)} />);
    const c = h.controls[h.controls.length - 1];
    emit(c, "start");
    api!.home();
    rerender(<Scene3D {...props} extents={wide} onReady={(a) => (api = a)} />);
    const cam = h.state!.camera as PerspectiveCamera;
    const home = cameraBoundsFor({ columnX, extents: wide }).home;
    expect(Math.round(cam.position.x)).toBe(Math.round(home.x));
  });
});

describe("accessible structure", () => {
  it("role=img wraps only the canvas: the stage list stays in the accessibility tree", () => {
    render(<Scene3D {...props} label="3 assets en 1 red" />);
    const img = screen.getByRole("img", { name: "3 assets en 1 red" });
    expect(img.querySelector("ol")).toBeNull();
    expect(img.querySelector("[data-testid=canvas]")).not.toBeNull();
    expect(screen.getByRole("list", { name: "Etapas del pipeline" })).toBeTruthy();
  });
});

describe("visibility and pause", () => {
  it("does not run the loop with a hidden tab: frameloop never, controls off, no invalidate", () => {
    setHidden(true);
    render(<Scene3D {...props} />);
    expect(h.canvasProps[h.canvasProps.length - 1].frameloop).toBe("never");
    expect(h.controls[h.controls.length - 1].enabled).toBe(false);
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("invalidates exactly once when the tab becomes visible again", async () => {
    setHidden(true);
    let api: SceneApi | null = null;
    render(<Scene3D {...props} onReady={(a) => (api = a)} />);
    api!.invalidate();
    expect(invalidate).not.toHaveBeenCalled();
    invalidate.mockClear();
    act(() => setHidden(false));
    await act(() => new Promise((r) => requestAnimationFrame(() => r(null))));
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(h.canvasProps[h.canvasProps.length - 1].frameloop).toBe("demand");
    expect(h.controls[h.controls.length - 1].enabled).toBe(true);
  });

  it("paused behaves like hidden", () => {
    const { rerender } = render(<Scene3D {...props} paused />);
    expect(h.canvasProps[h.canvasProps.length - 1].frameloop).toBe("never");
    expect(h.controls[h.controls.length - 1].enabled).toBe(false);
    rerender(<Scene3D {...props} />);
    expect(h.canvasProps[h.canvasProps.length - 1].frameloop).toBe("demand");
  });
});

describe("context loss", () => {
  it("calls onContextLost once per loss event (lost, restored, lost = two calls)", () => {
    const lost = vi.fn();
    render(<Scene3D {...props} onContextLost={lost} />);
    canvasEl.dispatchEvent(new Event("webglcontextlost", { cancelable: true }));
    expect(lost).toHaveBeenCalledTimes(1);
    canvasEl.dispatchEvent(new Event("webglcontextrestored"));
    canvasEl.dispatchEvent(new Event("webglcontextlost", { cancelable: true }));
    expect(lost).toHaveBeenCalledTimes(2);
  });

  it("calls onContextLost, prevents default, and re-invalidates on restore", () => {
    const lost = vi.fn();
    render(<Scene3D {...props} onContextLost={lost} />);
    const ev = new Event("webglcontextlost", { cancelable: true });
    canvasEl.dispatchEvent(ev);
    expect(lost).toHaveBeenCalledTimes(1);
    expect(ev.defaultPrevented).toBe(true);
    invalidate.mockClear();
    canvasEl.dispatchEvent(new Event("webglcontextrestored"));
    expect(invalidate).toHaveBeenCalledTimes(1);
  });
});

describe("disposal and StrictMode", () => {
  it("disposes geometries, materials and controls and removes listeners on unmount", async () => {
    const three = await import("three");
    const geo = vi.spyOn(three.BufferGeometry.prototype, "dispose");
    const mat = vi.spyOn(three.Material.prototype, "dispose");
    const lost = vi.fn();
    const addSpy = vi.spyOn(canvasEl, "addEventListener");
    const removeSpy = vi.spyOn(canvasEl, "removeEventListener");
    const docRemove = vi.spyOn(document, "removeEventListener");
    const { unmount } = render(<Scene3D {...props} onContextLost={lost} />);
    unmount();
    expect(geo).toHaveBeenCalledTimes(2); // plane + lane grid
    expect(mat).toHaveBeenCalledTimes(7); // 6 columns + lines
    expect(h.controls.every((c) => c.disposed)).toBe(true);
    expect(h.controls.every((c) => [...c.listeners.values()].every((s) => s.size === 0))).toBe(true);
    for (const [t, f, o] of addSpy.mock.calls) expect(removeSpy).toHaveBeenCalledWith(...(o === undefined ? [t, f] : [t, f, o]));
    expect(docRemove).toHaveBeenCalledWith("visibilitychange", expect.any(Function));
    canvasEl.dispatchEvent(new Event("webglcontextlost"));
    expect(lost).not.toHaveBeenCalled();
  });

  it("survives StrictMode's double mount without leaking controls or listeners", () => {
    const lost = vi.fn();
    const { unmount } = render(
      <StrictMode>
        <Scene3D {...props} onContextLost={lost} />
      </StrictMode>,
    );
    const live = h.controls.filter((c) => !c.disposed);
    expect(live).toHaveLength(1);
    canvasEl.dispatchEvent(new Event("webglcontextlost"));
    expect(lost).toHaveBeenCalledTimes(1); // one listener, not two
    unmount();
    expect(h.controls.every((c) => c.disposed)).toBe(true);
    expect(h.frameCbs).toHaveLength(0);
  });
});

describe("debug stats", () => {
  it("are not exposed by default (production, no ?stats)", () => {
    vi.stubEnv("DEV", false);
    vi.useFakeTimers();
    const { container } = render(<Scene3D {...props} />);
    h.frameCbs.forEach((cb) => cb({}, 0.016));
    act(() => vi.advanceTimersByTime(5000));
    const el = container.querySelector(".scene3d") as HTMLElement;
    expect(el.dataset.drawCalls).toBeUndefined();
    expect(el.dataset.geometries).toBeUndefined();
    expect(el.dataset.textures).toBeUndefined();
    expect(el.dataset.frameMs).toBeUndefined();
  });

  it("are exposed with ?stats=1, refreshed once per second, with a median frame time", () => {
    vi.stubEnv("DEV", false);
    window.history.replaceState({}, "", "/?stats=1");
    vi.useFakeTimers();
    const { container } = render(<Scene3D {...props} />);
    for (const ms of [10, 12, 100, 5000, 14, 16]) h.frameCbs.forEach((cb) => cb({}, ms / 1000));
    const el = container.querySelector(".scene3d") as HTMLElement;
    expect(el.dataset.drawCalls).toBeUndefined();
    act(() => vi.advanceTimersByTime(999));
    expect(el.dataset.drawCalls).toBeUndefined();
    act(() => vi.advanceTimersByTime(1));
    expect(el.dataset.drawCalls).toBe("7");
    expect(el.dataset.geometries).toBe("3");
    expect(el.dataset.textures).toBe("0");
    expect(Number(el.dataset.frameMs)).toBeCloseTo(14, 1);
  });

  it("are exposed in development", () => {
    vi.stubEnv("DEV", true);
    vi.useFakeTimers();
    const { container } = render(<Scene3D {...props} />);
    act(() => vi.advanceTimersByTime(1000));
    expect((container.querySelector(".scene3d") as HTMLElement).dataset.drawCalls).toBe("7");
  });
});

describe("wheel zoom", () => {
  const wheel = (init: WheelEventInit = {}) => canvasEl.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, ...init }));

  it("starts with zoom off so the page can scroll over the canvas", () => {
    render(<Scene3D {...props} />);
    expect((h.controls[0] as unknown as { enableZoom: boolean }).enableZoom).toBe(false);
  });

  it("zooms for a wheel with Ctrl or Meta, and only for that event", () => {
    render(<Scene3D {...props} />);
    const c = h.controls[0] as unknown as { enableZoom: boolean };
    wheel({ ctrlKey: true });
    expect(c.enableZoom).toBe(true);
    wheel();
    expect(c.enableZoom).toBe(false);
    wheel({ metaKey: true });
    expect(c.enableZoom).toBe(true);
  });

  it("zooms with a plain wheel while the stage that holds the canvas has focus", () => {
    const stage = document.createElement("div");
    stage.tabIndex = 0;
    stage.appendChild(canvasEl);
    document.body.appendChild(stage);
    render(<Scene3D {...props} />);
    const c = h.controls[0] as unknown as { enableZoom: boolean };
    wheel();
    expect(c.enableZoom).toBe(false);
    stage.focus();
    wheel();
    expect(c.enableZoom).toBe(true);
    stage.blur();
    wheel();
    expect(c.enableZoom).toBe(false);
    stage.remove();
  });

  it("removes its wheel listener on unmount", () => {
    const { unmount } = render(<Scene3D {...props} />);
    const c = h.controls[0] as unknown as { enableZoom: boolean };
    unmount();
    c.enableZoom = false;
    wheel({ ctrlKey: true });
    expect(c.enableZoom).toBe(false);
  });
});

describe("column legibility", () => {
  it("keeps every column visible, the empty ones dimmer, and the floor grid clear", () => {
    expect(COLUMN_OPACITY_DIM).toBeGreaterThanOrEqual(0.08);
    expect(COLUMN_OPACITY).toBeGreaterThan(COLUMN_OPACITY_DIM);
    expect(COLUMN_OPACITY).toBeLessThanOrEqual(0.3); // calm: not a wall of colour
    expect(GRID_OPACITY).toBeGreaterThanOrEqual(0.5);
    expect(LABEL_LIFT).toBeGreaterThan(1); // labels clear the column top
    expect(LABEL_LIFT).toBeLessThanOrEqual(1.3); // inside the camera's label headroom
  });
});
