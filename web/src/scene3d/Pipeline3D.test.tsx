import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initialState, type Entry, type FeedState } from "../store";
import { cameraBoundsFor, focusTarget, quantizeAspect } from "./camera";
import type { Node3D } from "./placement3d";
import { sceneExtents } from "./placement3d";

// jsdom has no WebGL: the scene parts are replaced by recorders, GSAP by a spy.
const h = vi.hoisted(() => ({
  scene: [] as Array<Record<string, any>>,
  nodes: [] as Array<Record<string, any>>,
  pulses: [] as Array<Record<string, any>>,
  api: null as any,
  timelines: [] as any[],
  quick: [] as any[],
  sets: [] as any[],
  cleanups: [] as Array<(() => void) | void>,
  reduce: false,
  mmReverts: 0,
}));

vi.mock("./Scene3D", async () => {
  const React = await import("react");
  return {
    default: (p: Record<string, any>) => {
      h.scene.push(p);
      React.useEffect(() => {
        p.onReady?.(h.api);
        return () => p.onReady?.(null);
      }, []); // eslint-disable-line react-hooks/exhaustive-deps
      return React.createElement("div", { "data-testid": "scene", "data-paused": String(!!p.paused) }, React.createElement("div", { role: "img", "aria-label": p.label }, "canvas"), p.children);
    },
  };
});
vi.mock("./Nodes", () => ({
  default: (p: Record<string, any>) => {
    h.nodes.push(p);
    return null;
  },
}));
vi.mock("./PulseLayer", () => ({
  default: (p: Record<string, any>) => {
    h.pulses.push(p);
    return null;
  },
}));
vi.mock("gsap", () => {
  const gsap = {
    matchMedia: () => ({
      add: (_c: unknown, fn: (ctx: unknown) => (() => void) | void) => {
        h.cleanups.push(fn({ conditions: { reduce: h.reduce, ok: !h.reduce } }));
      },
      revert: () => {
        h.mmReverts++;
        h.cleanups.splice(0).forEach((c) => c && c());
      },
    }),
    timeline: (vars: Record<string, any>) => {
      const tl: any = {
        vars,
        tos: [] as any[],
        killed: false,
        to(o: unknown, v: unknown) {
          tl.tos.push({ o, v });
          return tl;
        },
        kill() {
          tl.killed = true;
        },
      };
      h.timelines.push(tl);
      return tl;
    },
    quickTo: (el: unknown, prop: string, vars: unknown) => {
      const f = vi.fn();
      h.quick.push({ el, prop, vars, f });
      return f;
    },
    set: (el: unknown, v: unknown) => void h.sets.push({ el, v }),
  };
  return { gsap, default: gsap };
});
vi.mock("@gsap/react", async () => {
  const React = await import("react");
  return {
    useGSAP: (cb: () => (() => void) | void, cfg: { dependencies?: unknown[] }) => {
      React.useEffect(() => {
        const r = cb();
        return () => {
          if (typeof r === "function") r();
        };
      }, cfg.dependencies ?? []); // eslint-disable-line react-hooks/exhaustive-deps
      return { context: {}, contextSafe: (fn: unknown) => fn };
    },
  };
});

import Pipeline3D, { HINT_TEXT, PAUSED_TEXT, type Pipeline3DProps } from "./Pipeline3D";

const NOW = Date.parse("2026-10-12T10:00:00Z");
let seq = 0;
const asset = (pool: string, network: string, liq: string, name = pool): [string, Entry] => [
  `${network}:${pool}`,
  { msg: { kind: "asset_tick", ts: new Date(NOW - 1000).toISOString(), source: "t", mode: "demo", data: { network, pool_address: pool, name, liquidity_usd: liq, price_usd: "1.5" } }, ts: NOW - 1000, seq: ++seq },
];
function stateWith(rows: Array<[string, Entry]>): FeedState {
  return { ...initialState(), assets: new Map(rows) };
}
const rows = (n: number): Array<[string, Entry]> => Array.from({ length: n }, (_, i) => asset(`P${String(i).padStart(3, "0")}`, i % 2 ? "solana" : "base", String(1000 + i * 10)));

function props(over: Partial<Pipeline3DProps> = {}): Pipeline3DProps {
  return { state: stateWith(rows(3)), now: NOW, selectedKey: null, onSelect: vi.fn(), onDeselect: vi.fn(), reducedMotion: false, onContextLost: vi.fn(), ...over };
}
const lastNodes = (): Node3D[] => h.nodes[h.nodes.length - 1].nodes;
const lastScene = () => h.scene[h.scene.length - 1];
const stage = () => screen.getByRole("group", { name: "Pipeline 3D de assets vigilados" });

beforeEach(() => {
  for (const k of ["scene", "nodes", "pulses", "timelines", "quick", "sets", "cleanups"] as const) h[k].length = 0;
  h.reduce = false;
  h.mmReverts = 0;
  h.api = { invalidate: vi.fn(), focus: vi.fn(), home: vi.fn(), setUserMoved: vi.fn(), getPose: vi.fn(() => ({ position: { x: 1, y: 2, z: 3 }, target: { x: 0, y: 0, z: 0 } })) };
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("composition", () => {
  it("renders the stage wrapper with its accessibility contract", () => {
    render(<Pipeline3D {...props()} />);
    const s = stage();
    expect(s.getAttribute("tabindex")).toBe("0");
    expect(s.getAttribute("aria-roledescription")).toBe("vista tridimensional del pipeline");
    expect(screen.getByText(HINT_TEXT)).toBeTruthy();
    expect(screen.getByTestId("scene")).toBeTruthy();
  });

  it("passes columns, extents and the context-lost callback to the scene", () => {
    const onContextLost = vi.fn();
    render(<Pipeline3D {...props({ onContextLost })} />);
    const sc = lastScene();
    const want = sceneExtents(2);
    expect(sc.columnX).toEqual(want.columnX);
    expect(sc.extents).toEqual(want.extents);
    expect(sc.onContextLost).toBe(onContextLost);
    expect(sc.reducedMotion).toBe(false);
    expect(h.pulses[0].y).toBe(want.extents.height / 2);
    expect(h.pulses[0].columnX).toEqual(want.columnX);
  });

  it("defaults the metric to liquidity (highest liquidity highest) and honours the prop", () => {
    const { rerender } = render(<Pipeline3D {...props()} />);
    const ys = lastNodes().map((n) => n.y);
    expect(Math.max(...ys)).toBeGreaterThan(0);
    rerender(<Pipeline3D {...props({ metric: "age" })} />);
    expect(lastNodes().map((n) => n.y).every((y) => y === 0)).toBe(true); // equal ts
  });

  it("keeps the same nodes while only `now` ticks inside stage-neutral data", () => {
    const p = props();
    const { rerender } = render(<Pipeline3D {...p} />);
    const first = lastNodes();
    rerender(<Pipeline3D {...p} now={NOW + 1500} />);
    expect(lastNodes()).toBe(first); // stage map unchanged -> placement memo hit
  });

  it("builds the tooltip from the hovered node and clears it", () => {
    const p = props();
    render(<Pipeline3D {...p} />);
    const key = lastNodes()[0].key;
    act(() => h.nodes[h.nodes.length - 1].onHover({ key, x: 40, y: 30 }));
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toContain("Etapa inferida");
    expect(tip.textContent).toContain("Fuentes");
    act(() => h.nodes[h.nodes.length - 1].onHover(null));
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("shows pulse stats from the pulse layer", () => {
    render(<Pipeline3D {...props()} />);
    act(() => h.pulses[h.pulses.length - 1].onStats({ merged: 4, possiblyLost: 0, active: 7 }));
    expect(screen.getByText("pulsos agrupados: 4")).toBeTruthy();
    expect(screen.getByText("7")).toBeTruthy();
  });
});

describe("legend and hidden count", () => {
  it("states what the scene is and is not", () => {
    render(<Pipeline3D {...props()} />);
    const t = screen.getByRole("list", { name: "Leyenda de la escena" }).textContent!;
    expect(t).toContain("La etapa de cada asset se infiere de su última decisión u operación de los últimos 60 s, o de una posición abierta.");
    expect(t).toContain("actividad de todo el pipeline");
    expect(t).toContain("Libro y Estrategia: sin dato por asset");
    expect(t).toContain("No es un mapa de bloques ni de transacciones");
    expect(screen.getByRole("link", { name: "Ver como tabla" }).getAttribute("href")).toBe("#assets-table");
  });

  it("shows `y N más` only when nodes are hidden", () => {
    const { rerender } = render(<Pipeline3D {...props()} />);
    expect(screen.queryByText(/y \d+ más/)).toBeNull();
    rerender(<Pipeline3D {...props({ state: stateWith(rows(305)) })} />);
    expect(screen.getByText(/y 5 más/)).toBeTruthy();
  });
});

describe("accessible list and summary", () => {
  it("lists the 20 assets of most liquidity in order and selects", () => {
    const onSelect = vi.fn();
    render(<Pipeline3D {...props({ state: stateWith(rows(30)), onSelect })} />);
    const buttons = screen.getAllByRole("button", { name: /etapa/ });
    expect(buttons).toHaveLength(20);
    expect(buttons[0].textContent).toBe("P029, solana, etapa Fuentes");
    expect(buttons[19].textContent).toContain("P010");
    fireEvent.click(buttons[1]);
    expect(onSelect).toHaveBeenCalledWith("base:P028");
  });

  it("summarises in the aria-label, updating at most once per second", () => {
    const p = props({ state: stateWith(rows(4)) });
    const { rerender } = render(<Pipeline3D {...p} />);
    const label = () => screen.getByRole("img").getAttribute("aria-label");
    expect(label()).toBe("4 assets en 2 redes, 1 de 6 etapas con assets, último dato hace 1 s");
    rerender(<Pipeline3D {...p} state={stateWith(rows(6))} now={NOW + 300} />);
    expect(label()).toContain("4 assets"); // same second: unchanged
    rerender(<Pipeline3D {...p} state={stateWith(rows(6))} now={NOW + 1300} />);
    expect(label()).toContain("6 assets");
  });

  it("says so with no assets", () => {
    render(<Pipeline3D {...props({ state: stateWith([]) })} />);
    expect(screen.getByRole("img").getAttribute("aria-label")).toBe("Sin assets vigilados");
  });
});

describe("text robustness and out-of-view selection", () => {
  it("uses singular and plural in the summary", () => {
    const { rerender } = render(<Pipeline3D {...props({ state: stateWith(rows(1)) })} />);
    expect(screen.getByRole("img").getAttribute("aria-label")).toMatch(/^1 asset en 1 red, /);
    rerender(<Pipeline3D {...props({ state: stateWith(rows(4)), now: NOW + 2000 })} />);
    expect(screen.getByRole("img").getAttribute("aria-label")).toMatch(/^4 assets en 2 redes, /);
  });

  it("caps long names visually and keeps the full text and a title", () => {
    const long = "N".repeat(80);
    const st = stateWith([asset("P1", "solana", "1000", long)]);
    render(<Pipeline3D {...props({ state: st, selectedKey: "solana:P1" })} />);
    const btn = screen.getByRole("button", { name: new RegExp(long) });
    const bdi = btn.querySelector("bdi.pipeline3d__name") as HTMLElement;
    expect(bdi.getAttribute("title")).toBe(long);
    expect(bdi.textContent).toBe(long);
    const hud = document.querySelector(".pipeline3d__hud bdi.pipeline3d__name") as HTMLElement;
    expect(hud.getAttribute("title")).toBe(long);
  });

  it("a selected asset beyond the 3D cap is flagged in the HUD and F explains in the status line", () => {
    const st = stateWith(rows(305)); // P000 has the least liquidity: it is cut
    render(<Pipeline3D {...props({ state: st, selectedKey: "base:P000", intro: false })} />);
    expect(lastNodes().some((n) => n.key === "base:P000")).toBe(false);
    expect(document.querySelector(".pipeline3d__hud")!.textContent).toContain("(fuera de la vista 3D; ver tabla)");
    expect(screen.getByRole("status").textContent).toBe("");
    h.api.focus.mockClear();
    fireEvent.keyDown(stage(), { key: "f" });
    expect(h.api.focus).not.toHaveBeenCalled();
    expect(screen.getByRole("status").textContent).toContain("fuera de la vista 3D");
  });

  it("F marks the camera as user-chosen and R as home", () => {
    render(<Pipeline3D {...props({ selectedKey: "base:P000", reducedMotion: true })} />);
    fireEvent.keyDown(stage(), { key: "f" });
    expect(h.api.setUserMoved).toHaveBeenLastCalledWith(true);
    fireEvent.keyDown(stage(), { key: "r" });
    expect(h.api.setUserMoved).toHaveBeenLastCalledWith(false);
  });

  it("keeps the stage list reachable by role while the image has its own label", () => {
    render(<Pipeline3D {...props()} />);
    expect(screen.getByRole("img").getAttribute("aria-label")).toContain("assets");
  });
});

describe("selection", () => {
  it("calls onDeselect once when the selection vanished from the state", () => {
    const onDeselect = vi.fn();
    const p = props({ selectedKey: "base:gone", onDeselect });
    const { rerender } = render(<Pipeline3D {...p} />);
    expect(onDeselect).toHaveBeenCalledTimes(1);
    rerender(<Pipeline3D {...p} now={NOW + 5000} state={stateWith(rows(5))} />);
    expect(onDeselect).toHaveBeenCalledTimes(1);
  });

  it("does not call onDeselect for a present selection", () => {
    const onDeselect = vi.fn();
    render(<Pipeline3D {...props({ selectedKey: lastKey(), onDeselect })} />);
    expect(onDeselect).not.toHaveBeenCalled();
  });
});
function lastKey(): string {
  return rows(3)[0][0];
}

describe("keyboard", () => {
  const sel = () => props({ selectedKey: lastKey() });

  it("Escape deselects and returns focus to the stage, from the list too", () => {
    const onDeselect = vi.fn();
    render(<Pipeline3D {...props({ selectedKey: lastKey(), onDeselect })} />);
    const btn = screen.getAllByRole("button", { name: /etapa/ })[0];
    btn.focus();
    fireEvent.keyDown(btn, { key: "Escape" });
    expect(onDeselect).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(stage());
  });

  it("Escape without a selection does nothing and is not prevented", () => {
    const onDeselect = vi.fn();
    render(<Pipeline3D {...props({ onDeselect })} />);
    expect(fireEvent.keyDown(stage(), { key: "Escape" })).toBe(true);
    expect(onDeselect).not.toHaveBeenCalled();
  });

  it("F focuses the selected node, R goes home (jump under reduced motion)", () => {
    render(<Pipeline3D {...props({ ...sel(), reducedMotion: true })} />);
    const bounds = cameraBoundsFor({ ...sceneExtents(2), aspect: quantizeAspect(800, 480) });
    h.api.focus.mockClear();
    const node = lastNodes().find((n) => n.key === lastKey())!;
    expect(fireEvent.keyDown(stage(), { key: "f" })).toBe(false);
    expect(h.api.focus).toHaveBeenLastCalledWith(focusTarget(node, bounds));
    fireEvent.keyDown(stage(), { key: "R" });
    expect(h.api.focus).toHaveBeenLastCalledWith({ position: bounds.home, target: bounds.target });
  });

  it("F without a selection is not handled", () => {
    render(<Pipeline3D {...props()} />);
    expect(fireEvent.keyDown(stage(), { key: "f" })).toBe(true);
  });

  it("Space toggles the pause, shows the label and pauses the scene only", () => {
    const state = stateWith(rows(3));
    const { rerender } = render(<Pipeline3D {...props({ state })} />);
    const status = screen.getByRole("status");
    expect(status.textContent).toBe("");
    expect(lastScene().paused).toBe(false);
    expect(fireEvent.keyDown(stage(), { key: " " })).toBe(false);
    expect(screen.getByRole("status").textContent).toBe(PAUSED_TEXT);
    expect(lastScene().paused).toBe(true);
    // data keeps flowing into the nodes while paused
    rerender(<Pipeline3D {...props({ state: stateWith(rows(6)) })} />);
    expect(lastNodes()).toHaveLength(6);
    fireEvent.keyDown(stage(), { key: " " });
    expect(screen.getByRole("status").textContent).toBe("");
    expect(lastScene().paused).toBe(false);
  });

  it("Space on a focused button is left to the button", () => {
    render(<Pipeline3D {...props()} />);
    const btn = screen.getAllByRole("button", { name: /etapa/ })[0];
    expect(fireEvent.keyDown(btn, { key: " " })).toBe(true);
    expect(lastScene().paused).toBe(false);
  });

  it("ignores ctrl/meta/alt combinations and typing targets", () => {
    const onDeselect = vi.fn();
    render(<Pipeline3D {...props({ selectedKey: lastKey(), onDeselect })} />);
    for (const mod of ["ctrlKey", "metaKey", "altKey"]) {
      expect(fireEvent.keyDown(stage(), { key: " ", [mod]: true })).toBe(true);
      expect(fireEvent.keyDown(stage(), { key: "Escape", [mod]: true })).toBe(true);
    }
    expect(lastScene().paused).toBe(false);
    expect(onDeselect).not.toHaveBeenCalled();
    const input = document.createElement("input");
    stage().appendChild(input);
    expect(fireEvent.keyDown(input, { key: " " })).toBe(true);
    expect(fireEvent.keyDown(input, { key: "Escape" })).toBe(true);
    expect(lastScene().paused).toBe(false);
    expect(onDeselect).not.toHaveBeenCalled();
  });

  it("registers no document-level key listeners (handlers live on the component)", () => {
    const add = vi.spyOn(document, "addEventListener");
    const { unmount } = render(<Pipeline3D {...props()} />);
    const keyAdds = add.mock.calls.filter((c) => String(c[0]).startsWith("key"));
    expect(keyAdds).toHaveLength(0);
    unmount();
    add.mockRestore();
  });
});

describe("GSAP", () => {
  it("focuses the camera with one short timeline when a node gets selected", () => {
    const { rerender } = render(<Pipeline3D {...props({ intro: false })} />);
    expect(h.timelines).toHaveLength(0);
    rerender(<Pipeline3D {...props({ intro: false, selectedKey: lastKey() })} />);
    expect(h.timelines).toHaveLength(1);
    const tl = h.timelines[0];
    expect(tl.tos).toHaveLength(1);
    expect(tl.tos[0].v.duration).toBeCloseTo(0.7, 5);
    expect(tl.tos[0].v.ease).toBe("power2.inOut");
    // The tween ends exactly on camera.ts' clamped focus pose.
    const bounds = cameraBoundsFor({ ...sceneExtents(2), aspect: quantizeAspect(800, 480) });
    const node = lastNodes().find((n) => n.key === lastKey())!;
    const want = focusTarget(node, bounds);
    expect(tl.tos[0].v.px).toBeCloseTo(want.position.x, 9);
    expect(tl.tos[0].v.ty).toBeCloseTo(want.target.y, 9);
    expect(want.target.x).toBeGreaterThanOrEqual(bounds.panMin.x);
    expect(want.target.x).toBeLessThanOrEqual(bounds.panMax.x);
    // Each tick goes through api.focus with the tweened pose.
    h.api.focus.mockClear();
    Object.assign(tl.tos[0].o, { px: 5, py: 6, pz: 7, tx: 1, ty: 2, tz: 3 });
    tl.vars.onUpdate();
    expect(h.api.focus).toHaveBeenCalledWith({ position: { x: 5, y: 6, z: 7 }, target: { x: 1, y: 2, z: 3 } });
  });

  it("starts from the current pose and kills the running tween before a new one", () => {
    const { rerender } = render(<Pipeline3D {...props({ intro: false })} />);
    rerender(<Pipeline3D {...props({ intro: false, selectedKey: rows(3)[0][0] })} />);
    expect(h.timelines[0].tos[0].o).toMatchObject({ px: 1, py: 2, pz: 3 });
    rerender(<Pipeline3D {...props({ intro: false, selectedKey: rows(3)[1][0] })} />);
    expect(h.timelines).toHaveLength(2);
    expect(h.timelines[0].killed).toBe(true);
    expect(h.timelines[1].killed).toBe(false);
  });

  it("keeps a nonexistent selection from tweening", () => {
    render(<Pipeline3D {...props({ intro: false, selectedKey: "base:gone" })} />);
    expect(h.timelines).toHaveLength(0);
  });

  it("plays the entry once: further away, easing to home, and not again", () => {
    const { rerender } = render(<Pipeline3D {...props()} />);
    expect(h.timelines).toHaveLength(1);
    const bounds = cameraBoundsFor({ ...sceneExtents(2), aspect: quantizeAspect(800, 480) });
    const v = h.timelines[0].tos[0].v;
    expect(v.px).toBeCloseTo(bounds.home.x, 9);
    expect(v.duration).toBeGreaterThan(1);
    const start = h.timelines[0].tos[0].o;
    expect(Math.hypot(start.px - bounds.target.x, start.py - bounds.target.y, start.pz - bounds.target.z)).toBeGreaterThan(
      Math.hypot(bounds.home.x - bounds.target.x, bounds.home.y - bounds.target.y, bounds.home.z - bounds.target.z),
    );
    const homeD = Math.hypot(bounds.home.x - bounds.target.x, bounds.home.y - bounds.target.y, bounds.home.z - bounds.target.z);
    const startD = Math.hypot(start.px - bounds.target.x, start.py - bounds.target.y, start.pz - bounds.target.z);
    expect(startD / homeD).toBeCloseTo(1.3, 6);
    rerender(<Pipeline3D {...props({ now: NOW + 3000 })} />);
    expect(h.timelines).toHaveLength(1);
  });

  it("fits the home pose to the stage aspect (quantised) and tells the scene", () => {
    render(<Pipeline3D {...props()} />);
    expect(lastScene().aspect).toBe(quantizeAspect(800, 480));
  });

  it("does not play the entry when intro is false", () => {
    render(<Pipeline3D {...props({ intro: false })} />);
    expect(h.timelines).toHaveLength(0);
  });

  it("creates no tween under the reducedMotion prop: the camera jumps", () => {
    const { rerender } = render(<Pipeline3D {...props({ reducedMotion: true })} />);
    rerender(<Pipeline3D {...props({ reducedMotion: true, selectedKey: lastKey() })} />);
    expect(h.timelines).toHaveLength(0);
    expect(h.quick).toHaveLength(0);
    expect(h.api.focus).toHaveBeenCalled();
  });

  it("creates no tween under the OS reduce branch of matchMedia", () => {
    h.reduce = true;
    const { rerender } = render(<Pipeline3D {...props({ reducedMotion: false })} />);
    rerender(<Pipeline3D {...props({ reducedMotion: false, selectedKey: lastKey() })} />);
    expect(h.timelines).toHaveLength(0);
    expect(h.quick).toHaveLength(0);
    expect(h.api.focus).toHaveBeenCalled();
  });

  it("animates HUD counters with opacity only, and not on first render", () => {
    const { rerender } = render(<Pipeline3D {...props()} />);
    expect(h.quick.map((q) => q.prop)).toEqual(["opacity", "opacity"]);
    expect(h.quick.every((q) => q.f.mock.calls.length === 0)).toBe(true);
    rerender(<Pipeline3D {...props({ state: stateWith(rows(5)) })} />);
    expect(h.quick[0].f).toHaveBeenCalledWith(1);
    expect(h.sets.every((s) => Object.keys(s.v).join() === "opacity")).toBe(true);
    act(() => h.pulses[h.pulses.length - 1].onStats({ merged: 0, possiblyLost: 0, active: 3 }));
    expect(h.quick[1].f).toHaveBeenCalledWith(1);
  });

  it("kills the running tween when the user grabs the camera", () => {
    render(<Pipeline3D {...props()} />);
    expect(h.timelines[0].killed).toBe(false);
    fireEvent.pointerDown(stage());
    expect(h.timelines[0].killed).toBe(true);
  });

  it("kills tweens and reverts matchMedia on unmount", () => {
    const { unmount } = render(<Pipeline3D {...props()} />);
    expect(h.timelines[0].killed).toBe(false);
    unmount();
    expect(h.timelines[0].killed).toBe(true);
    expect(h.mmReverts).toBeGreaterThan(0);
  });

  it("R and F tween too when motion is allowed", () => {
    render(<Pipeline3D {...props({ intro: false, selectedKey: lastKey() })} />);
    const n = h.timelines.length;
    fireEvent.keyDown(stage(), { key: "r" });
    expect(h.timelines).toHaveLength(n + 1);
    expect(h.timelines[n - 1].killed).toBe(true);
    fireEvent.keyDown(stage(), { key: "f" });
    expect(h.timelines).toHaveLength(n + 2);
  });
});

describe("lifecycle", () => {
  it("is StrictMode safe and releases everything", () => {
    const { unmount } = render(
      <StrictMode>
        <Pipeline3D {...props({ selectedKey: lastKey() })} />
      </StrictMode>,
    );
    expect(stage()).toBeTruthy();
    fireEvent.keyDown(stage(), { key: " " });
    expect(lastScene().paused).toBe(true);
    unmount();
    expect(h.timelines.every((t) => t.killed)).toBe(true);
  });
});

describe("integration carry-overs", () => {
  it("keeps the same nodes array on a price-only tick under liquidity, not under relativePrice", () => {
    const p = props();
    const { rerender } = render(<Pipeline3D {...p} />);
    const first = lastNodes();
    const bumped = new Map(p.state.assets);
    for (const [k, e] of bumped) bumped.set(k, { ...e, msg: { ...e.msg, data: { ...e.msg.data, price_usd: "99.9" } } });
    rerender(<Pipeline3D {...p} state={{ ...p.state, assets: bumped }} />);
    expect(lastNodes()).toBe(first);
    const q = props({ metric: "relativePrice" });
    const r = render(<Pipeline3D {...q} />);
    const before = lastNodes();
    const changed = new Map(q.state.assets);
    const [k0, e0] = [...changed][0];
    changed.set(k0, { ...e0, msg: { ...e0.msg, data: { ...e0.msg.data, price_usd: "0.01" } } });
    r.rerender(<Pipeline3D {...q} state={{ ...q.state, assets: changed }} />);
    expect(lastNodes()).not.toBe(before);
  });

  it("wraps the network of the list buttons in <bdi> and strips bidi controls", () => {
    const rowsX = [asset("PX", "sol\u202Eana", "5000")];
    render(<Pipeline3D {...props({ state: stateWith(rowsX) })} />);
    const btn = screen.getAllByRole("button", { name: /etapa/ })[0];
    const bdis = btn.querySelectorAll("bdi");
    expect(bdis).toHaveLength(2);
    expect(bdis[1].textContent).toBe("solana");
  });

  it("Escape with a selection but no onDeselect is not swallowed", () => {
    render(<Pipeline3D {...props({ selectedKey: lastKey(), onDeselect: undefined })} />);
    expect(fireEvent.keyDown(stage(), { key: "Escape" })).toBe(true);
  });

  it("Escape clears the tooltip and tells Nodes to drop its internal hover", () => {
    render(<Pipeline3D {...props()} />);
    const key = lastNodes()[0].key;
    const token = h.nodes[h.nodes.length - 1].clearHoverToken;
    act(() => h.nodes[h.nodes.length - 1].onHover({ key, x: 4, y: 4 }));
    expect(screen.getByRole("tooltip")).toBeTruthy();
    fireEvent.keyDown(stage(), { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(h.nodes[h.nodes.length - 1].clearHoverToken).toBe(token + 1);
  });

  it("shows the zoom hint only while hovering an unfocused stage", () => {
    render(<Pipeline3D {...props()} />);
    const hint = () => document.querySelector(".pipeline3d__zoomhint") as HTMLElement;
    expect(hint().getAttribute("data-visible")).toBe("false");
    expect(hint().textContent).toBe("Ctrl + rueda para acercar");
    fireEvent.pointerEnter(stage());
    expect(hint().getAttribute("data-visible")).toBe("true");
    fireEvent.focus(stage());
    expect(hint().getAttribute("data-visible")).toBe("false");
    fireEvent.blur(stage());
    expect(hint().getAttribute("data-visible")).toBe("true");
    fireEvent.pointerLeave(stage());
    expect(hint().getAttribute("data-visible")).toBe("false");
  });
});
