// Instanced asset nodes of the 3D scene: ONE InstancedMesh for the bodies and
// two more for the state rings (solid and dashed), so the whole layer is three
// draw calls however many nodes there are (at most MAX_INSTANCES).
//
// States are drawn with SHAPE as well as colour (never colour alone):
//   watching  neutral Bruma body, no ring
//   position  teal body + DOUBLE solid halo (stage "ledger")
//   rejected  neutral body kept + DASHED red ring (recent rejection)
//   stale     smaller, dimmed body + one THIN solid ring (hollow look)
//   selected  thick solid band (two overlapping solid rings), light colour
//   hovered   body grown by 25 %
// Rings are billboards: each frame the camera quaternion is copied into their
// instance matrices (Matrix4.compose with reused objects, no allocation).
//
// Picking: pointer handlers only store normalised coordinates and a dirty flag
// in refs; the single Raycaster (reused, with a reused result array and
// non-recursive) runs inside useFrame, once, only while dirty. The hover
// callback fires only when the hovered node changes. A click is a pointerup
// within CLICK_SLOP_PX of its pointerdown; it selects the node under the
// pointer (resolved in the next frame) and clicking empty space does nothing.
// Nothing runs while idle: frames are requested only while nodes move or the
// pointer needs a pick.
//
// Pick area: bodies can be a few pixels wide, so picking runs against a fourth
// InstancedMesh ("nodes-pick", same instance matrices but scale
// max(radius, PICK_MIN_RADIUS_WORLD)). It has visible = false: three's
// Raycaster ignores `visible` (it only tests layers) while the renderer skips
// invisible objects, so it costs no draw call. Hover feedback grows the visible
// body only. The nearest hit wins.
//
// Pointer rules: only the first pointer (activeId) can produce a click, and only
// with button 0; a second simultaneous pointer or any other button makes the
// gesture a drag (no click, no hover) until every pointer is up. Non-mouse
// pointers never hover. A tap is latched on pointerup in `clickPending`, which
// pointerleave does NOT clear (touch fires leave right after up), and resolved
// in the next frame.
//
// Nothing is allocated inside useFrame (three allocates its own intersection
// records while raycasting).

import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import {
  Color,
  DoubleSide,
  DynamicDrawUsage,
  Group,
  InstancedBufferAttribute,
  InstancedMesh,
  Matrix4,
  MeshBasicMaterial,
  Quaternion,
  Raycaster,
  RingGeometry,
  SphereGeometry,
  Sphere,
  Vector2,
  Vector3,
  type BufferGeometry,
  type Intersection,
} from "three";
import { mergeGeometries } from "three/addons/utils/BufferGeometryUtils.js";
import { MAX_NODES } from "../map/layout";
import { stepInto, type Node3D } from "./placement3d";
import type { SceneApi } from "./Scene3D";

export const MAX_INSTANCES = MAX_NODES; // 300
export const CLICK_SLOP_PX = 4;
// Minimum pick radius in world units: about 8 px at the home pose distance
// (45 degree fov, ~60 units away on a ~900 px tall canvas: one unit is ~19 px
// there, so 0.45 is ~8 px). Bodies are at least 0.15.
export const PICK_MIN_RADIUS_WORLD = 0.45;

// Per-node state flags.
export const FLAG_POSITION = 1;
export const FLAG_REJECTED = 2;
export const FLAG_STALE = 4;
export const FLAG_SELECTED = 8;
export const FLAG_HOVERED = 16;

export const STALE_BODY_SCALE = 0.7;
export const STALE_DIM = 0.45;
export const HOVER_BODY_SCALE = 1.25;
const RING_INNER = 0.85; // inner radius of a ring (outer is 1)
const DASH_SEGMENTS = 12;

export type RingShape = "solid" | "dashed";
// Index into the ring colour palette.
export const RING_SELECTED = 0;
export const RING_POSITION = 1;
export const RING_REJECTED = 2;
export const RING_STALE = 3;
export interface RingSpec {
  shape: RingShape;
  scale: number; // outer radius as a multiple of the node radius
  color: number;
}

const SELECTED_RINGS: readonly RingSpec[] = [
  { shape: "solid", scale: 2.05, color: RING_SELECTED },
  { shape: "solid", scale: 2.25, color: RING_SELECTED },
];
const POSITION_RINGS: readonly RingSpec[] = [
  { shape: "solid", scale: 1.25, color: RING_POSITION },
  { shape: "solid", scale: 1.55, color: RING_POSITION },
];
const REJECTED_RINGS: readonly RingSpec[] = [{ shape: "dashed", scale: 1.55, color: RING_REJECTED }];
const STALE_RINGS: readonly RingSpec[] = [{ shape: "solid", scale: 1.25, color: RING_STALE }];

// Rings for every flag combination, built once so the frame loop only indexes.
export const RING_TABLE: readonly (readonly RingSpec[])[] = Array.from({ length: 32 }, (_, f) => [
  ...(f & FLAG_POSITION ? POSITION_RINGS : []),
  ...(f & FLAG_REJECTED ? REJECTED_RINGS : []),
  ...(f & FLAG_STALE ? STALE_RINGS : []),
  ...(f & FLAG_SELECTED ? SELECTED_RINGS : []),
]);

export function nodeFlags(n: Pick<Node3D, "stage" | "stale" | "rejected">): number {
  return (n.stage === "ledger" ? FLAG_POSITION : 0) | (n.rejected ? FLAG_REJECTED : 0) | (n.stale ? FLAG_STALE : 0);
}

// Colours of the body: 0 neutral, 1 position. The rejected body stays neutral.
export const bodyColorIndex = (flags: number): 0 | 1 => (flags & FLAG_POSITION ? 1 : 0);

export function bodyScale(flags: number): number {
  return (flags & FLAG_STALE ? STALE_BODY_SCALE : 1) * (flags & FLAG_HOVERED ? HOVER_BODY_SCALE : 1);
}

const SOLID_CAP = MAX_INSTANCES * 3 + 2; // position (2) + stale (1) per node, plus the selected band
const DASH_CAP = MAX_INSTANCES;

// Mutable, preallocated store of the node layer.
export interface NodeStore {
  count: number;
  keys: string[];
  targets: Float32Array;
  positions: Float32Array;
  radii: Float32Array;
  flags: Uint8Array; // node flags only (no selection/hover)
  scratch: Float32Array;
  oldKeys: string[];
  seen: boolean; // a non-empty batch has been loaded before
}

export function createStore(): NodeStore {
  return {
    count: 0,
    keys: new Array<string>(MAX_INSTANCES).fill(""),
    targets: new Float32Array(MAX_INSTANCES * 3),
    positions: new Float32Array(MAX_INSTANCES * 3),
    radii: new Float32Array(MAX_INSTANCES),
    flags: new Uint8Array(MAX_INSTANCES),
    scratch: new Float32Array(MAX_INSTANCES * 3),
    oldKeys: new Array<string>(MAX_INSTANCES).fill(""),
    seen: false,
  };
}

// Load a new nodes array into the store. Nodes that existed keep their current
// position and glide to the new target; new ones appear AT their target, except
// the very first batch, which starts at the origin (a fly-in) unless
// reducedMotion. Removed keys disappear. At most MAX_INSTANCES are kept.
export function syncStore(store: NodeStore, nodes: readonly Node3D[], reducedMotion: boolean): void {
  const n = Math.min(nodes.length, MAX_INSTANCES);
  const oldCount = store.count;
  const oldIndex = new Map<string, number>();
  for (let i = 0; i < oldCount; i++) {
    store.oldKeys[i] = store.keys[i];
    oldIndex.set(store.keys[i], i);
  }
  store.scratch.set(store.positions.subarray(0, oldCount * 3));
  const firstBatch = !store.seen && n > 0;
  for (let i = 0; i < n; i++) {
    const node = nodes[i];
    store.keys[i] = node.key;
    store.targets[i * 3] = node.x;
    store.targets[i * 3 + 1] = node.y;
    store.targets[i * 3 + 2] = node.z;
    store.radii[i] = node.radius;
    store.flags[i] = nodeFlags(node);
    const prev = oldIndex.get(node.key);
    if (prev !== undefined) {
      store.positions[i * 3] = store.scratch[prev * 3];
      store.positions[i * 3 + 1] = store.scratch[prev * 3 + 1];
      store.positions[i * 3 + 2] = store.scratch[prev * 3 + 2];
    } else if (firstBatch && !reducedMotion) {
      store.positions[i * 3] = 0;
      store.positions[i * 3 + 1] = 0;
      store.positions[i * 3 + 2] = 0;
    } else {
      store.positions[i * 3] = node.x;
      store.positions[i * 3 + 1] = node.y;
      store.positions[i * 3 + 2] = node.z;
    }
  }
  store.count = n;
  if (n > 0) store.seen = true;
}

export function indexOfKey(store: NodeStore, key: string | null | undefined): number {
  if (key === null || key === undefined) return -1;
  for (let i = 0; i < store.count; i++) if (store.keys[i] === key) return i;
  return -1;
}

export interface Palette {
  body: Float32Array; // 2 colours (neutral, position), linear rgb
  ring: Float32Array; // 4 colours (selected, position, rejected, stale)
}

const BODY_TOKENS: Array<[string, string]> = [
  ["--bruma", "#7e93a3"],
  ["--state-position", "#0e9f88"],
];
const RING_TOKENS: Array<[string, string]> = [
  ["--niebla", "#c9d4dc"],
  ["--state-position", "#0e9f88"],
  ["--state-rejection", "#f0566e"],
  ["--bruma", "#7e93a3"],
];
const RING_STALE_DIM = 0.7;

function readToken(name: string, fallback: string): string {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v !== "" ? v : fallback;
  } catch {
    return fallback;
  }
}

export function readPalette(): Palette {
  const c = new Color();
  const fill = (toks: Array<[string, string]>, dim: (i: number) => number): Float32Array => {
    const out = new Float32Array(toks.length * 3);
    toks.forEach(([name, fb], i) => {
      c.set(readToken(name, fb));
      const k = dim(i);
      out[i * 3] = c.r * k;
      out[i * 3 + 1] = c.g * k;
      out[i * 3 + 2] = c.b * k;
    });
    return out;
  };
  return { body: fill(BODY_TOKENS, () => 1), ring: fill(RING_TOKENS, (i) => (i === RING_STALE ? RING_STALE_DIM : 1)) };
}

function buildDashedRing(): BufferGeometry {
  const step = (Math.PI * 2) / DASH_SEGMENTS;
  const arcs: RingGeometry[] = [];
  for (let k = 0; k < DASH_SEGMENTS; k++) arcs.push(new RingGeometry(RING_INNER, 1, 4, 1, k * step, step / 2));
  const merged = mergeGeometries(arcs);
  arcs.forEach((g) => g.dispose());
  return merged;
}

function instancedWithColor(geometry: BufferGeometry, material: MeshBasicMaterial, capacity: number): InstancedMesh {
  const mesh = new InstancedMesh(geometry, material, capacity);
  mesh.instanceMatrix.setUsage(DynamicDrawUsage);
  mesh.instanceColor = new InstancedBufferAttribute(new Float32Array(capacity * 3), 3);
  mesh.instanceColor.setUsage(DynamicDrawUsage);
  mesh.count = 0;
  mesh.frustumCulled = false; // instances move outside the geometry's own bounds
  // Fixed generous bounds so Raycaster never recomputes them from moving instances.
  mesh.boundingSphere = new Sphere(new Vector3(), 1e6);
  return mesh;
}

function markUpdated(m: InstancedMesh): void {
  m.instanceMatrix.needsUpdate = true;
  if (m.instanceColor) m.instanceColor.needsUpdate = true;
}

export interface NodesProps {
  nodes: readonly Node3D[];
  selectedKey: string | null;
  hoveredKey?: string | null;
  onSelect(key: string): void;
  onHover(info: { key: string; x: number; y: number } | null): void;
  reducedMotion: boolean;
  api: SceneApi | null;
  // Fly the first batch in from the origin (default). Task 9 may switch it off.
  intro?: boolean;
  // Bumping this number drops the pointer's hover (Escape): the next pointer move picks again.
  clearHoverToken?: number;
}

export default function Nodes({ nodes, selectedKey, hoveredKey = null, onSelect, onHover, reducedMotion, api, intro = true, clearHoverToken = 0 }: NodesProps) {
  const scene = useThree((s) => s.scene);
  const camera = useThree((s) => s.camera);
  const gl = useThree((s) => s.gl);
  const invalidateRaw = useThree((s) => s.invalidate);

  const store = useMemo(createStore, []);
  const palette = useMemo(readPalette, []);
  const res = useMemo(() => {
    const bodyGeo = new SphereGeometry(1, 12, 8);
    const ringGeo = new RingGeometry(RING_INNER, 1, 40, 1);
    const dashGeo = buildDashedRing();
    const bodyMat = new MeshBasicMaterial();
    const ringMat = new MeshBasicMaterial({ side: DoubleSide });
    const dashMat = new MeshBasicMaterial({ side: DoubleSide });
    const pickMat = new MeshBasicMaterial({ colorWrite: false, depthWrite: false });
    const body = instancedWithColor(bodyGeo, bodyMat, MAX_INSTANCES);
    body.name = "nodes-body";
    const solid = instancedWithColor(ringGeo, ringMat, SOLID_CAP);
    solid.name = "nodes-rings-solid";
    const dashed = instancedWithColor(dashGeo, dashMat, DASH_CAP);
    dashed.name = "nodes-rings-dashed";
    const pick = new InstancedMesh(bodyGeo, pickMat, MAX_INSTANCES); // shares the body geometry
    pick.name = "nodes-pick";
    pick.instanceMatrix.setUsage(DynamicDrawUsage);
    pick.count = 0;
    pick.visible = false; // raycastable, never rendered
    pick.frustumCulled = false;
    pick.boundingSphere = new Sphere(new Vector3(), 1e6);
    const root = new Group();
    root.name = "nodes";
    root.add(body, solid, dashed, pick);
    return { geometries: [bodyGeo, ringGeo, dashGeo], materials: [bodyMat, ringMat, dashMat, pickMat], body, solid, dashed, pick, root };
  }, []);
  const tmp = useMemo(
    () => ({
      raycaster: new Raycaster(),
      hits: [] as Intersection[],
      ndc: new Vector2(),
      matrix: new Matrix4(),
      pos: new Vector3(),
      scl: new Vector3(),
      quat: new Quaternion(),
      camMatrix: new Float32Array(16),
    }),
    [],
  );

  // Latest props for handlers and the frame loop.
  const live = useRef({ onSelect, onHover, reducedMotion, intro, api, invalidateRaw, selectedIdx: -1, hoveredIdx: -1 });
  live.current.onSelect = onSelect;
  live.current.onHover = onHover;
  live.current.reducedMotion = reducedMotion;
  live.current.intro = intro;
  live.current.api = api;
  live.current.invalidateRaw = invalidateRaw;

  // Pointer state: written by event handlers, read by the frame loop.
  const ptr = useRef({
    inside: false,
    dirty: false,
    clickPending: false,
    px: 0, // pixels inside the canvas
    py: 0,
    downX: 0,
    downY: 0,
    down: false,
    dragged: false,
    activeId: -1,
    hoverOk: true, // the pointer that last moved/clicked is a mouse
    activeButton: 0,
    pointers: 0, // pointers currently down
    hoverKey: null as string | null,
  });

  const requestFrame = (): void => {
    const a = live.current.api;
    if (a) a.invalidate();
    else live.current.invalidateRaw();
  };

  // Mount the three meshes in the scene; dispose everything on unmount.
  useEffect(() => {
    scene.add(res.root);
    return () => {
      scene.remove(res.root);
      res.body.dispose();
      res.solid.dispose();
      res.dashed.dispose();
      res.pick.dispose();
      res.geometries.forEach((g) => g.dispose());
      res.materials.forEach((m) => m.dispose());
    };
  }, [scene, res]);

  // New nodes array: load it, recompute the selection/hover indices, drop a
  // hover whose node has gone, and ask for frames.
  useEffect(() => {
    syncStore(store, nodes, reducedMotion || !live.current.intro);
    live.current.selectedIdx = indexOfKey(store, selectedKey);
    live.current.hoveredIdx = indexOfKey(store, hoveredKey);
    const p = ptr.current;
    if (p.hoverKey !== null && indexOfKey(store, p.hoverKey) < 0) {
      p.hoverKey = null;
      live.current.onHover(null);
    }
    if (p.inside) p.dirty = true;
    requestFrame();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodes, store]);

  useEffect(() => {
    live.current.selectedIdx = indexOfKey(store, selectedKey);
    live.current.hoveredIdx = indexOfKey(store, hoveredKey);
    requestFrame();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedKey, hoveredKey, reducedMotion, store]);

  useEffect(() => {
    const p = ptr.current;
    if (p.hoverKey !== null) {
      p.hoverKey = null;
      live.current.onHover(null);
    }
    p.dirty = false;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clearHoverToken]);

  // Pointer handlers: store coordinates and flags only, never raycast here.
  useEffect(() => {
    const el = gl.domElement;
    const setCoords = (e: MouseEvent): void => {
      const r = el.getBoundingClientRect();
      const w = r.width > 0 ? r.width : 1;
      const h = r.height > 0 ? r.height : 1;
      const p = ptr.current;
      p.px = e.clientX - r.left;
      p.py = e.clientY - r.top;
      tmp.ndc.set((p.px / w) * 2 - 1, -(p.py / h) * 2 + 1);
    };
    const clearHover = (): void => {
      const p = ptr.current;
      if (p.hoverKey !== null) {
        p.hoverKey = null;
        live.current.onHover(null);
      }
    };
    const idOf = (e: MouseEvent): number => (e as PointerEvent).pointerId ?? 0;
    const isMouse = (e: MouseEvent): boolean => {
      const t = (e as PointerEvent).pointerType;
      return t === undefined || t === "" || t === "mouse";
    };
    const onMove = (e: MouseEvent): void => {
      const p = ptr.current;
      if (p.down && idOf(e) !== p.activeId) return; // another finger/pointer
      if (p.down) {
        if (!p.dragged && Math.hypot(e.clientX - p.downX, e.clientY - p.downY) > CLICK_SLOP_PX) {
          p.dragged = true;
          clearHover(); // orbiting: no tooltip
        }
        if (p.dragged) return;
      }
      if (!isMouse(e)) return; // touch and pen never hover
      p.hoverOk = true;
      setCoords(e);
      p.inside = true;
      p.dirty = true;
      requestFrame();
    };
    const onDown = (e: MouseEvent): void => {
      const p = ptr.current;
      p.pointers++;
      if (p.pointers > 1 || e.button !== 0) {
        // A second pointer or a non-primary button: a drag (pan/zoom), never a click.
        p.dragged = true;
        if (!p.down) {
          p.down = true;
          p.activeId = idOf(e);
        }
        clearHover();
        return;
      }
      p.down = true;
      p.dragged = false;
      p.activeId = idOf(e);
      p.activeButton = e.button;
      p.downX = e.clientX;
      p.downY = e.clientY;
    };
    const onUp = (e: MouseEvent): void => {
      const p = ptr.current;
      p.pointers = Math.max(0, p.pointers - 1);
      if (!p.down) return;
      const isActive = idOf(e) === p.activeId;
      if (p.pointers > 0) return; // the gesture continues with the others
      const click = isActive && !p.dragged && e.button === 0 && p.activeButton === 0 && Math.hypot(e.clientX - p.downX, e.clientY - p.downY) <= CLICK_SLOP_PX;
      p.down = false;
      p.dragged = false;
      p.activeId = -1;
      if (!click) return;
      setCoords(e);
      p.dirty = true;
      p.clickPending = true; // survives pointerleave
      p.hoverOk = isMouse(e);
      if (p.hoverOk) p.inside = true;
      requestFrame();
    };
    const onLeave = (e: MouseEvent): void => {
      const p = ptr.current;
      if (p.down && idOf(e) !== p.activeId) return;
      p.inside = false;
      if (!p.clickPending) p.dirty = false;
      clearHover(); // only the hover is cleared, never a latched click
    };
    const onCancel = (): void => {
      const p = ptr.current;
      p.down = false;
      p.dragged = false;
      p.pointers = 0;
      p.activeId = -1;
      p.clickPending = false;
    };
    el.addEventListener("pointermove", onMove);
    el.addEventListener("pointerdown", onDown);
    el.addEventListener("pointerup", onUp);
    el.addEventListener("pointerleave", onLeave);
    el.addEventListener("pointercancel", onCancel);
    return () => {
      el.removeEventListener("pointermove", onMove);
      el.removeEventListener("pointerdown", onDown);
      el.removeEventListener("pointerup", onUp);
      el.removeEventListener("pointerleave", onLeave);
      el.removeEventListener("pointercancel", onCancel);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gl, tmp]);

  useFrame((_state, delta) => {
    const moving = stepInto(store.positions, store.targets, store.count, delta, live.current.reducedMotion);

    const { body, solid, dashed, pick } = res;
    const pickArr = pick.instanceMatrix.array as Float32Array;
    const bodyArr = body.instanceMatrix.array as Float32Array;
    const bodyCol = (body.instanceColor as InstancedBufferAttribute).array as Float32Array;
    const solidCol = (solid.instanceColor as InstancedBufferAttribute).array as Float32Array;
    const dashCol = (dashed.instanceColor as InstancedBufferAttribute).array as Float32Array;
    const n = store.count;
    const sel = live.current.selectedIdx;
    const hov = live.current.hoveredIdx;
    camera.updateMatrixWorld();
    tmp.quat.copy(camera.quaternion);
    let ns = 0;
    let nd = 0;
    for (let i = 0; i < n; i++) {
      const f = store.flags[i] | (i === sel ? FLAG_SELECTED : 0) | (i === hov ? FLAG_HOVERED : 0);
      const x = store.positions[i * 3];
      const y = store.positions[i * 3 + 1];
      const z = store.positions[i * 3 + 2];
      const r = store.radii[i];
      const s = r * bodyScale(f);
      const o = i * 16;
      bodyArr[o] = s;
      bodyArr[o + 1] = 0;
      bodyArr[o + 2] = 0;
      bodyArr[o + 3] = 0;
      bodyArr[o + 4] = 0;
      bodyArr[o + 5] = s;
      bodyArr[o + 6] = 0;
      bodyArr[o + 7] = 0;
      bodyArr[o + 8] = 0;
      bodyArr[o + 9] = 0;
      bodyArr[o + 10] = s;
      bodyArr[o + 11] = 0;
      bodyArr[o + 12] = x;
      bodyArr[o + 13] = y;
      bodyArr[o + 14] = z;
      bodyArr[o + 15] = 1;
      const ps = r > PICK_MIN_RADIUS_WORLD ? r : PICK_MIN_RADIUS_WORLD; // pick area ignores the hover growth
      for (let k = 0; k < 16; k++) pickArr[o + k] = 0;
      pickArr[o] = ps;
      pickArr[o + 5] = ps;
      pickArr[o + 10] = ps;
      pickArr[o + 12] = x;
      pickArr[o + 13] = y;
      pickArr[o + 14] = z;
      pickArr[o + 15] = 1;
      const bc = bodyColorIndex(f) * 3;
      const dim = f & FLAG_STALE ? STALE_DIM : 1;
      bodyCol[i * 3] = palette.body[bc] * dim;
      bodyCol[i * 3 + 1] = palette.body[bc + 1] * dim;
      bodyCol[i * 3 + 2] = palette.body[bc + 2] * dim;

      const specs = RING_TABLE[f & 31];
      for (let k = 0; k < specs.length; k++) {
        const spec = specs[k];
        const dashedRing = spec.shape === "dashed";
        if (dashedRing ? nd >= DASH_CAP : ns >= SOLID_CAP) continue;
        const slot = dashedRing ? nd++ : ns++;
        const rs = r * spec.scale;
        tmp.pos.set(x, y, z);
        tmp.scl.set(rs, rs, rs);
        tmp.matrix.compose(tmp.pos, tmp.quat, tmp.scl);
        const mesh = dashedRing ? dashed : solid;
        tmp.matrix.toArray(mesh.instanceMatrix.array as Float32Array, slot * 16);
        const col = dashedRing ? dashCol : solidCol;
        const c = spec.color * 3;
        col[slot * 3] = palette.ring[c];
        col[slot * 3 + 1] = palette.ring[c + 1];
        col[slot * 3 + 2] = palette.ring[c + 2];
      }
    }
    body.count = n;
    solid.count = ns;
    dashed.count = nd;
    pick.count = n;
    markUpdated(body);
    markUpdated(solid);
    markUpdated(dashed);
    markUpdated(pick);

    // Picking: only here, only when dirty, once per frame.
    const p = ptr.current;
    // Nodes sliding or the camera moving under a resting pointer: pick again.
    const ce = camera.matrixWorld.elements;
    let camMoved = false;
    for (let k = 0; k < 16; k++) {
      if (tmp.camMatrix[k] !== ce[k]) {
        camMoved = true;
        tmp.camMatrix[k] = ce[k];
      }
    }
    if (p.inside && (moving || camMoved)) p.dirty = true;
    if (p.dirty) {
      p.dirty = false;
      tmp.raycaster.setFromCamera(tmp.ndc, camera);
      tmp.hits.length = 0;
      tmp.raycaster.intersectObject(pick, false, tmp.hits);
      const id = tmp.hits.length > 0 ? tmp.hits[0].instanceId : undefined;
      const key = id !== undefined && id < n ? store.keys[id] : null;
      if (p.hoverOk && key !== p.hoverKey) {
        p.hoverKey = key;
        live.current.onHover(key === null ? null : { key, x: p.px, y: p.py });
      }
      if (p.clickPending) {
        p.clickPending = false;
        if (key !== null) live.current.onSelect(key);
      }
    }

    if (moving) requestFrame();
  });

  return null;
}
