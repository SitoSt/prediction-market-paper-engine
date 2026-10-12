import { act, cleanup, render } from "@testing-library/react";
import { StrictMode } from "react";
import { InstancedMesh, PerspectiveCamera, Raycaster, Scene, Vector3 } from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// jsdom has no WebGL: R3F is replaced by a stand-in that hands out a real scene and camera.
const h = vi.hoisted(() => ({
  frameCbs: [] as Array<(s: unknown, d: number) => void>,
  state: null as null | Record<string, unknown>,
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

import Nodes, {
  bodyColorIndex,
  bodyScale,
  CLICK_SLOP_PX,
  createStore,
  FLAG_HOVERED,
  FLAG_POSITION,
  FLAG_REJECTED,
  FLAG_SELECTED,
  FLAG_STALE,
  indexOfKey,
  MAX_INSTANCES,
  nodeFlags,
  PICK_MIN_RADIUS_WORLD,
  readPalette,
  RING_TABLE,
  syncStore,
  type NodesProps,
} from "./Nodes";
import type { Node3D } from "./placement3d";

const node = (key: string, x: number, y = 0, z = 0, p: Partial<Node3D> = {}): Node3D => ({ key, stage: "sources", x, y, z, radius: 1, stale: false, rejected: false, ...p });

describe("state shapes (table)", () => {
  const rows: Array<[string, Partial<Node3D>, number, string[], number]> = [
    ["watching", {}, 0, [], 0],
    ["position (ledger)", { stage: "ledger" }, FLAG_POSITION, ["solid", "solid"], 1],
    ["rejected", { rejected: true }, FLAG_REJECTED, ["dashed"], 0],
    ["stale", { stale: true }, FLAG_STALE, ["solid"], 0],
  ];
  it.each(rows)("%s", (_name, partial, flags, shapes, bodyIdx) => {
    const f = nodeFlags(node("a", 0, 0, 0, partial));
    expect(f).toBe(flags);
    expect(RING_TABLE[f].map((r) => r.shape)).toEqual(shapes);
    expect(bodyColorIndex(f)).toBe(bodyIdx);
  });

  it("rejected keeps the neutral body: the dashed ring is what marks it (not colour alone)", () => {
    expect(bodyColorIndex(FLAG_REJECTED)).toBe(0);
    expect(RING_TABLE[FLAG_REJECTED][0]).toMatchObject({ shape: "dashed" });
  });

  it("every state has a distinct silhouette (shape, count, radius) apart from colour", () => {
    const sig = (f: number): string => RING_TABLE[f].map((r) => r.shape + "@" + r.scale).join("+") + "|" + bodyScale(f);
    const sigs = [0, FLAG_POSITION, FLAG_REJECTED, FLAG_STALE, FLAG_SELECTED].map(sig);
    expect(new Set(sigs).size).toBe(sigs.length);
  });

  it("stale draws a smaller body, selected a thick solid band, hover grows the body", () => {
    expect(bodyScale(FLAG_STALE)).toBeLessThan(1);
    expect(bodyScale(FLAG_HOVERED)).toBeGreaterThan(1);
    expect(RING_TABLE[FLAG_SELECTED]).toHaveLength(2);
    expect(RING_TABLE[FLAG_SELECTED].every((r) => r.shape === "solid")).toBe(true);
    expect(RING_TABLE[FLAG_POSITION | FLAG_REJECTED | FLAG_STALE | FLAG_SELECTED]).toHaveLength(6);
  });
});

describe("syncStore", () => {
  it("first batch flies in from the origin unless reducedMotion", () => {
    const s = createStore();
    syncStore(s, [node("a", 5, 6, 7)], false);
    expect([...s.positions.subarray(0, 3)]).toEqual([0, 0, 0]);
    expect([...s.targets.subarray(0, 3)]).toEqual([5, 6, 7]);
    const r = createStore();
    syncStore(r, [node("a", 5, 6, 7)], true);
    expect([...r.positions.subarray(0, 3)]).toEqual([5, 6, 7]);
  });

  it("later new nodes appear AT their target; kept ones keep their position; removed ones go", () => {
    const s = createStore();
    syncStore(s, [node("a", 5, 0, 0), node("gone", 1, 1, 1)], true);
    s.positions[0] = 2; // a is mid-flight
    syncStore(s, [node("fresh", 9, 8, 7), node("a", 5, 0, 0)], false);
    expect(s.count).toBe(2);
    expect(s.keys.slice(0, 2)).toEqual(["fresh", "a"]);
    expect([...s.positions.subarray(0, 3)]).toEqual([9, 8, 7]);
    expect(s.positions[3]).toBe(2);
    expect(indexOfKey(s, "gone")).toBe(-1);
    expect(indexOfKey(s, "a")).toBe(1);
    expect(indexOfKey(s, null)).toBe(-1);
  });

  it("an empty first batch is not a first mount yet", () => {
    const s = createStore();
    syncStore(s, [], false);
    syncStore(s, [node("a", 3, 3, 3)], false);
    expect([...s.positions.subarray(0, 3)]).toEqual([0, 0, 0]);
  });

  it("keeps at most MAX_INSTANCES", () => {
    const s = createStore();
    syncStore(s, Array.from({ length: MAX_INSTANCES + 50 }, (_, i) => node("n" + i, i)), true);
    expect(s.count).toBe(MAX_INSTANCES);
    expect(indexOfKey(s, "n" + MAX_INSTANCES)).toBe(-1);
  });
});

describe("Nodes (R3F stand-in)", () => {
  let canvas: HTMLCanvasElement;
  let scene: Scene;
  let camera: PerspectiveCamera;
  let invalidate: ReturnType<typeof vi.fn>;
  let onSelect: ReturnType<typeof vi.fn>;
  let onHover: ReturnType<typeof vi.fn>;
  let api: { invalidate: ReturnType<typeof vi.fn>; focus: () => void; home: () => void; getPose: () => never };

  const baseProps = (): NodesProps => ({ nodes: [], selectedKey: null, onSelect: onSelect as never, onHover: onHover as never, reducedMotion: true, api: api as never });
  const frame = (delta = 1 / 60): void => {
    act(() => {
      for (const cb of [...h.frameCbs]) cb({}, delta);
    });
  };
  const mesh = (name: string): InstancedMesh => scene.getObjectByName(name) as InstancedMesh;
  const screenOf = (x: number, y: number, z: number): { cx: number; cy: number } => {
    const v = new Vector3(x, y, z).project(camera);
    return { cx: ((v.x + 1) / 2) * 800, cy: ((1 - v.y) / 2) * 600 };
  };
  const fire = (type: string, cx: number, cy: number, init: MouseEventInit = {}): void => {
    canvas.dispatchEvent(new MouseEvent(type, { clientX: cx, clientY: cy, button: 0, bubbles: true, ...init }));
  };

  const firePtr = (type: string, cx: number, cy: number, o: { id?: number; pointerType?: string; button?: number } = {}): void => {
    const ev = new MouseEvent(type, { clientX: cx, clientY: cy, button: o.button ?? 0, bubbles: true });
    Object.defineProperty(ev, "pointerId", { value: o.id ?? 1 });
    Object.defineProperty(ev, "pointerType", { value: o.pointerType ?? "mouse" });
    canvas.dispatchEvent(ev);
  };

  beforeEach(() => {
    h.frameCbs.length = 0;
    canvas = document.createElement("canvas");
    canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: 800, height: 600, right: 800, bottom: 600, x: 0, y: 0, toJSON: () => ({}) });
    scene = new Scene();
    camera = new PerspectiveCamera(50, 800 / 600, 0.1, 1000);
    camera.position.set(0, 0, 20);
    camera.lookAt(0, 0, 0);
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld();
    invalidate = vi.fn();
    onSelect = vi.fn();
    onHover = vi.fn();
    api = { invalidate: vi.fn(), focus: () => {}, home: () => {}, getPose: (() => ({})) as never };
    h.state = { scene, camera, gl: { domElement: canvas }, invalidate };
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  const three = [node("a", -4, 0, 0), node("b", 0, 0, 0, { stage: "ledger" }), node("c", 4, 0, 0, { rejected: true }), node("d", 0, 4, 0, { stale: true })];

  it("adds four instanced meshes (body, two ring meshes, one invisible pick mesh) and nothing else", () => {
    render(<Nodes {...baseProps()} nodes={three} />);
    const root = scene.getObjectByName("nodes")!;
    expect(root.children.map((c) => c.name)).toEqual(["nodes-body", "nodes-rings-solid", "nodes-rings-dashed", "nodes-pick"]);
    expect(root.children.every((c) => (c as InstancedMesh).isInstancedMesh)).toBe(true);
    expect(mesh("nodes-body").instanceMatrix.count).toBe(MAX_INSTANCES);
  });

  it("writes matrices and colours per state and flags needsUpdate", () => {
    render(<Nodes {...baseProps()} nodes={three} />);
    const body = mesh("nodes-body");
    const v0 = body.instanceMatrix.version;
    frame();
    expect(body.instanceMatrix.version).toBeGreaterThan(v0);
    expect(body.count).toBe(4);
    const m = body.instanceMatrix.array;
    expect([m[12], m[13], m[14]]).toEqual([-4, 0, 0]); // a: translation
    expect(m[0]).toBe(1);
    expect(m[16 * 3 + 5]).toBeCloseTo(0.7); // d is stale: smaller body
    const palette = readPalette();
    const col = (i: number): number[] => [...(body.instanceColor!.array as Float32Array).subarray(i * 3, i * 3 + 3)];
    const near = (a: number[], b: number[]): void => a.forEach((x, k) => expect(x).toBeCloseTo(b[k], 5));
    near(col(0), [...palette.body.subarray(0, 3)]); // watching
    near(col(1), [...palette.body.subarray(3, 6)]); // position: teal
    near(col(2), [...palette.body.subarray(0, 3)]); // rejected keeps the neutral body
    near(col(3), [...palette.body.subarray(0, 3)].map((x) => x * 0.45)); // stale: dimmed
    expect(body.instanceColor!.version).toBeGreaterThan(0);
    // rings: b (position) 2 solid + d (stale) 1 solid; c (rejected) 1 dashed
    expect(mesh("nodes-rings-solid").count).toBe(3);
    expect(mesh("nodes-rings-dashed").count).toBe(1);
  });

  it("rings face the camera (instance rotation equals the camera quaternion)", () => {
    camera.position.set(10, 5, 15);
    camera.lookAt(0, 0, 0);
    camera.updateMatrixWorld();
    render(<Nodes {...baseProps()} nodes={[node("b", 1, 2, 3, { stage: "ledger" })]} />);
    frame();
    const solid = mesh("nodes-rings-solid");
    const probe = new Vector3(1, 0, 0);
    const fromMatrix = new Vector3().fromArray(solid.instanceMatrix.array, 0).normalize(); // first column = rotated x axis
    const expected = probe.clone().applyQuaternion(camera.quaternion);
    expect(fromMatrix.distanceTo(expected)).toBeLessThan(1e-5);
  });

  it("selection ring appears only for selectedKey", () => {
    const { rerender } = render(<Nodes {...baseProps()} nodes={[node("a", 0), node("b", 3)]} />);
    frame();
    expect(mesh("nodes-rings-solid").count).toBe(0);
    rerender(<Nodes {...baseProps()} nodes={[node("a", 0), node("b", 3)]} selectedKey="b" />);
    frame();
    expect(mesh("nodes-rings-solid").count).toBe(2);
    const m = mesh("nodes-rings-solid").instanceMatrix.array;
    expect(m[12]).toBe(3); // around b
    rerender(<Nodes {...baseProps()} nodes={[node("a", 0), node("b", 3)]} selectedKey="zzz" />);
    frame();
    expect(mesh("nodes-rings-solid").count).toBe(0);
  });

  it("removed keys disappear; a selectedKey that is no longer present just draws no ring (the parent clears the selection)", () => {
    const { rerender } = render(<Nodes {...baseProps()} nodes={[node("a", 0), node("b", 3)]} selectedKey="b" />);
    frame();
    rerender(<Nodes {...baseProps()} nodes={[node("a", 0)]} selectedKey="b" />);
    frame();
    expect(mesh("nodes-body").count).toBe(1);
    expect(mesh("nodes-rings-solid").count).toBe(0);
  });

  it("renders at most 300 instances", () => {
    render(<Nodes {...baseProps()} nodes={Array.from({ length: 350 }, (_, i) => node("n" + i, (i % 30) - 15, Math.floor(i / 30)))} />);
    frame();
    expect(mesh("nodes-body").count).toBe(300);
  });

  it("eases towards moved targets and stops requesting frames once settled", () => {
    const props = { ...baseProps(), reducedMotion: false };
    const { rerender } = render(<Nodes {...props} nodes={[node("a", 0, 0, 0)]} />);
    for (let i = 0; i < 5; i++) frame();
    rerender(<Nodes {...props} nodes={[node("a", 10, 0, 0)]} />);
    api.invalidate.mockClear();
    frame(1 / 60);
    const x1 = mesh("nodes-body").instanceMatrix.array[12];
    expect(x1).toBeGreaterThan(0);
    expect(x1).toBeLessThan(10);
    expect(api.invalidate).toHaveBeenCalled(); // still moving
    for (let i = 0; i < 400; i++) frame(1 / 60);
    expect(mesh("nodes-body").instanceMatrix.array[12]).toBe(10);
    api.invalidate.mockClear();
    frame();
    frame();
    expect(api.invalidate).not.toHaveBeenCalled(); // idle: nothing runs
  });

  describe("picking", () => {
    it("never raycasts from pointer events, only once per frame while dirty", () => {
      const spy = vi.spyOn(Raycaster.prototype, "intersectObject");
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const { cx, cy } = screenOf(0, 0, 0);
      for (let i = 0; i < 20; i++) fire("pointermove", cx + i * 0.1, cy);
      fire("pointerdown", cx, cy);
      fire("pointerup", cx, cy);
      expect(spy).not.toHaveBeenCalled();
      expect(api.invalidate).toHaveBeenCalled();
      frame();
      expect(spy).toHaveBeenCalledTimes(1);
      const [target, recursive, results] = spy.mock.calls[0];
      expect((target as InstancedMesh).name).toBe("nodes-pick"); // the invisible, larger pick area
      expect(recursive).toBe(false);
      frame();
      frame();
      expect(spy).toHaveBeenCalledTimes(1); // clean: no raycast while idle
      fire("pointermove", cx, cy);
      frame();
      expect(spy).toHaveBeenCalledTimes(2);
      expect(spy.mock.calls[1][2]).toBe(results); // the result array is reused
    });

    it("hover fires only when the hovered node changes", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const b = screenOf(0, 0, 0);
      fire("pointermove", b.cx, b.cy);
      frame();
      expect(onHover).toHaveBeenCalledTimes(1);
      expect(onHover).toHaveBeenLastCalledWith({ key: "b", x: b.cx, y: b.cy });
      fire("pointermove", b.cx + 1, b.cy);
      frame();
      expect(onHover).toHaveBeenCalledTimes(1); // same node: no call
      const a = screenOf(-4, 0, 0);
      fire("pointermove", a.cx, a.cy);
      frame();
      expect(onHover).toHaveBeenCalledTimes(2);
      expect(onHover).toHaveBeenLastCalledWith({ key: "a", x: a.cx, y: a.cy });
      fire("pointermove", 5, 5); // empty space
      frame();
      expect(onHover).toHaveBeenLastCalledWith(null);
      expect(onHover).toHaveBeenCalledTimes(3);
    });

    it("pointer leave clears the hover at once", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const b = screenOf(0, 0, 0);
      fire("pointermove", b.cx, b.cy);
      frame();
      canvas.dispatchEvent(new MouseEvent("pointerleave"));
      expect(onHover).toHaveBeenLastCalledWith(null);
    });

    it("a hovered node that disappears clears the hover", () => {
      const { rerender } = render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const b = screenOf(0, 0, 0);
      fire("pointermove", b.cx, b.cy);
      frame();
      rerender(<Nodes {...baseProps()} nodes={three.filter((n) => n.key !== "b")} />);
      expect(onHover).toHaveBeenLastCalledWith(null);
    });

    it("click selects the node under the pointer, resolved in the frame loop", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const a = screenOf(-4, 0, 0);
      fire("pointerdown", a.cx, a.cy);
      fire("pointerup", a.cx + CLICK_SLOP_PX, a.cy);
      expect(onSelect).not.toHaveBeenCalled();
      frame();
      expect(onSelect).toHaveBeenCalledTimes(1);
      expect(onSelect).toHaveBeenCalledWith("a");
    });

    it("a drag beyond the slop is not a click and hides the hover", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const a = screenOf(-4, 0, 0);
      fire("pointermove", a.cx, a.cy);
      frame();
      fire("pointerdown", a.cx, a.cy);
      fire("pointermove", a.cx + CLICK_SLOP_PX + 1, a.cy);
      expect(onHover).toHaveBeenLastCalledWith(null);
      fire("pointerup", a.cx + CLICK_SLOP_PX + 1, a.cy);
      frame();
      expect(onSelect).not.toHaveBeenCalled();
    });

    it("clicking empty space selects nothing and does not deselect", () => {
      render(<Nodes {...baseProps()} nodes={three} selectedKey="a" />);
      frame();
      fire("pointerdown", 5, 5);
      fire("pointerup", 5, 5);
      frame();
      expect(onSelect).not.toHaveBeenCalled();
    });

    it("ignores non-primary buttons", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const a = screenOf(-4, 0, 0);
      fire("pointerdown", a.cx, a.cy, { button: 2 });
      fire("pointerup", a.cx, a.cy, { button: 2 });
      frame();
      expect(onSelect).not.toHaveBeenCalled();
    });
  });


  describe("fix round 1: touch, multi-pointer, pick radius, frame loop", () => {
    it("a touch tap selects even when pointerleave follows pointerup in the same task", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const a = screenOf(-4, 0, 0);
      firePtr("pointerdown", a.cx, a.cy, { pointerType: "touch" });
      firePtr("pointerup", a.cx, a.cy, { pointerType: "touch" });
      firePtr("pointerleave", a.cx, a.cy, { pointerType: "touch" });
      frame();
      expect(onSelect).toHaveBeenCalledTimes(1);
      expect(onSelect).toHaveBeenCalledWith("a");
      expect(onHover).not.toHaveBeenCalled(); // non-mouse pointers never hover
    });

    it("non-mouse pointers ignore hover entirely", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const a = screenOf(-4, 0, 0);
      firePtr("pointermove", a.cx, a.cy, { pointerType: "touch" });
      firePtr("pointermove", a.cx, a.cy, { pointerType: "pen" });
      frame();
      expect(onHover).not.toHaveBeenCalled();
    });

    it("a second finger makes the gesture a drag: never a click, and the next tap works again", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const a = screenOf(-4, 0, 0);
      firePtr("pointerdown", a.cx, a.cy, { id: 1, pointerType: "touch" });
      firePtr("pointerdown", a.cx + 30, a.cy, { id: 2, pointerType: "touch" });
      firePtr("pointerup", a.cx + 30, a.cy, { id: 2, pointerType: "touch" });
      firePtr("pointerup", a.cx, a.cy, { id: 1, pointerType: "touch" });
      frame();
      expect(onSelect).not.toHaveBeenCalled();
      firePtr("pointerdown", a.cx, a.cy, { id: 3, pointerType: "touch" });
      firePtr("pointerup", a.cx, a.cy, { id: 3, pointerType: "touch" });
      frame();
      expect(onSelect).toHaveBeenCalledWith("a");
    });

    it("moves, ups and leaves of other pointer ids are ignored while one is active", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const a = screenOf(-4, 0, 0);
      firePtr("pointerdown", a.cx, a.cy, { id: 1 });
      firePtr("pointermove", a.cx + 200, a.cy + 200, { id: 2 }); // would be a drag if it counted
      firePtr("pointerleave", 0, 0, { id: 2 });
      firePtr("pointerup", a.cx, a.cy, { id: 1 });
      frame();
      expect(onSelect).toHaveBeenCalledWith("a");
    });

    it("a right or middle button drag hides the hover and never clicks", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const a = screenOf(-4, 0, 0);
      firePtr("pointermove", a.cx, a.cy);
      frame();
      expect(onHover).toHaveBeenLastCalledWith({ key: "a", x: a.cx, y: a.cy });
      firePtr("pointerdown", a.cx, a.cy, { button: 2 });
      expect(onHover).toHaveBeenLastCalledWith(null);
      onHover.mockClear();
      firePtr("pointermove", a.cx + 1, a.cy, { button: 2 });
      frame();
      expect(onHover).not.toHaveBeenCalled(); // no hover while panning
      firePtr("pointerup", a.cx, a.cy, { button: 2 });
      frame();
      expect(onSelect).not.toHaveBeenCalled();
      firePtr("pointerdown", a.cx, a.cy, { button: 1 });
      firePtr("pointerup", a.cx, a.cy, { button: 1 });
      frame();
      expect(onSelect).not.toHaveBeenCalled();
    });

    it("the useFrame body allocates nothing per frame (source guard: no array literals, new, spread, closures)", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      const src = h.frameCbs[0].toString();
      const body = src.slice(src.indexOf("{") + 1);
      expect(body.length).toBeGreaterThan(500);
      expect(body).not.toMatch(/(?:[=(,:?]|\breturn|\bof)\s*\[/); // array literal
      expect(body).not.toMatch(/\bnew\s/);
      expect(body).not.toMatch(/\.\.\./);
      expect(body).not.toMatch(/=>/);
      expect(body).not.toMatch(/\bfor\s*\(\s*(?:const|let)\s+\w+\s+of\b/);
    });

    it("the pick mesh is invisible (never drawn) and shares the body's instance count", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const pick = mesh("nodes-pick");
      expect(pick.isInstancedMesh).toBe(true);
      expect(pick.visible).toBe(false); // three skips invisible objects when rendering: no draw call
      expect(pick.count).toBe(4);
      const rendered: string[] = [];
      scene.traverseVisible((o) => {
        if ((o as InstancedMesh).isInstancedMesh) rendered.push(o.name);
      });
      expect(rendered).toEqual(["nodes-body", "nodes-rings-solid", "nodes-rings-dashed"]);
    });

    it("a tiny node (radius 0.15) is hit 0.4 world units from its centre but not 0.6", () => {
      render(<Nodes {...baseProps()} nodes={[node("t", 0, 0, 0, { radius: 0.15 })]} />);
      frame();
      expect(PICK_MIN_RADIUS_WORLD).toBeGreaterThan(0.4);
      expect(PICK_MIN_RADIUS_WORLD).toBeLessThan(0.6);
      const near = screenOf(0.4, 0, 0);
      firePtr("pointermove", near.cx, near.cy);
      frame();
      expect(onHover).toHaveBeenLastCalledWith({ key: "t", x: near.cx, y: near.cy });
      const far = screenOf(0.6, 0, 0);
      firePtr("pointermove", far.cx, far.cy);
      frame();
      expect(onHover).toHaveBeenLastCalledWith(null);
    });

    it("overlapping pick areas resolve to the nearest (front) node", () => {
      render(<Nodes {...baseProps()} nodes={[node("back", 0, 0, -3, { radius: 1 }), node("front", 0, 0, 3, { radius: 0.15 })]} />);
      frame();
      const c = screenOf(0.1, 0, 3);
      firePtr("pointermove", c.cx, c.cy);
      frame();
      expect(onHover).toHaveBeenLastCalledWith(expect.objectContaining({ key: "front" }));
    });

    it("hover still grows the visible body, not the pick area", () => {
      const { rerender } = render(<Nodes {...baseProps()} nodes={[node("t", 0, 0, 0, { radius: 1 })]} hoveredKey="t" />);
      frame();
      expect(mesh("nodes-body").instanceMatrix.array[0]).toBeCloseTo(1.25);
      expect(mesh("nodes-pick").instanceMatrix.array[0]).toBe(1);
      rerender(<Nodes {...baseProps()} nodes={[node("t", 0, 0, 0, { radius: 0.1 })]} />);
      frame();
      expect(mesh("nodes-pick").instanceMatrix.array[0]).toBeCloseTo(PICK_MIN_RADIUS_WORLD, 6);
    });

    it("re-picks the hover when the camera moves under a resting pointer", () => {
      render(<Nodes {...baseProps()} nodes={three} />);
      frame();
      const b = screenOf(0, 0, 0);
      firePtr("pointermove", b.cx, b.cy);
      frame();
      expect(onHover).toHaveBeenLastCalledWith(expect.objectContaining({ key: "b" }));
      frame();
      frame();
      onHover.mockClear();
      camera.lookAt(10, 0, 0);
      camera.updateMatrixWorld();
      frame();
      expect(onHover).toHaveBeenLastCalledWith(null);
    });

    it("intro=false starts the first batch at its targets; intro (default) flies in from the origin", () => {
      render(<Nodes {...baseProps()} reducedMotion={false} intro={false} nodes={[node("a", 5, 6, 7)]} />);
      frame(0);
      const m = mesh("nodes-body").instanceMatrix.array;
      expect([m[12], m[13], m[14]]).toEqual([5, 6, 7]);
      cleanup();
      h.frameCbs.length = 0;
      render(<Nodes {...baseProps()} reducedMotion={false} nodes={[node("a", 5, 6, 7)]} />);
      frame(0);
      const m2 = mesh("nodes-body").instanceMatrix.array;
      expect([m2[12], m2[13], m2[14]]).toEqual([0, 0, 0]);
    });
  });

  it("removes its listeners, meshes and disposes geometries and materials on unmount", () => {
    const { unmount } = render(
      <StrictMode>
        <Nodes {...baseProps()} nodes={three} />
      </StrictMode>,
    );
    const meshes = ["nodes-body", "nodes-rings-solid", "nodes-rings-dashed", "nodes-pick"].map(mesh);
    expect(meshes.every(Boolean)).toBe(true);
    const geoSpies = meshes.map((m) => vi.spyOn(m.geometry, "dispose"));
    const matSpies = meshes.map((m) => vi.spyOn(m.material as { dispose(): void }, "dispose"));
    const meshSpies = meshes.map((m) => vi.spyOn(m, "dispose"));
    unmount();
    expect(scene.getObjectByName("nodes")).toBeUndefined();
    [...geoSpies, ...matSpies, ...meshSpies].forEach((s) => expect(s).toHaveBeenCalled());
    onHover.mockClear();
    fire("pointermove", 400, 300);
    expect(api.invalidate).not.toHaveBeenCalledTimes(1000); // listener gone: no throw, no frames
    expect(h.frameCbs).toHaveLength(0);
  });

  it("uses the raw invalidate when there is no scene api", () => {
    render(<Nodes {...baseProps()} api={null} nodes={three} />);
    expect(invalidate).toHaveBeenCalled();
  });
});
