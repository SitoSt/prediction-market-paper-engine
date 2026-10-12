// R3F shell of the pipeline scene: canvas, six stage columns, floor lines,
// orbit camera with limits, and the lifecycle (hidden tab, lost context,
// disposal). Nodes and pulses are children that call `api.invalidate()` on the
// frames they animate. No lights: every material is a MeshBasicMaterial /
// LineBasicMaterial. Nothing is created inside useFrame.

import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import {
  BufferGeometry,
  Color,
  DoubleSide,
  Float32BufferAttribute,
  LineBasicMaterial,
  MeshBasicMaterial,
  PlaneGeometry,
  type PerspectiveCamera,
  Vector3,
} from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { CAMERA_FOV_DEG, cameraBoundsFor, clampCamera, reframe, type CameraBounds, type Pose, type Vec3 } from "./camera";
import { STAGES, STAGE_LABELS, STAGE_NOTE, type Stage } from "./stages";

export interface SceneExtents {
  width: number;
  depth: number;
  height: number;
}

export interface SceneApi {
  // Ask for one more frame. A no-op while the scene is paused or the tab hidden.
  invalidate(): void;
  // Put the camera at `pose` immediately (clamped to the bounds). Animations
  // (GSAP) tween a plain pose and call this on every tick.
  focus(pose: Pose): void;
  home(): void; // also clears the user-moved flag
  // Tells the scene whether the user (or a user-requested focus) chose the current
  // pose: a chosen pose survives a bounds change, an untouched one follows the new home.
  setUserMoved(moved: boolean): void;
  getPose(): Pose;
}

export interface Scene3DProps {
  columnX: readonly number[];
  extents: SceneExtents;
  reducedMotion: boolean;
  paused?: boolean;
  label?: string; // accessible name of the 3D image: role="img" wraps ONLY the canvas, never the stage list
  aspect?: number; // quantised stage aspect (camera.quantizeAspect), fits the home pose
  onContextLost: () => void;
  // Called with the api when it is (re)created, and with null on unmount or
  // before a new api replaces it (only when the camera/bounds identity changed).
  onReady?: (api: SceneApi | null) => void;
  children?: ReactNode;
}

const FALLBACK_BG = "#0F151B";
const DPR: [number, number] = [1, 2];
const GL_PROPS = { antialias: true, powerPreference: "high-performance" } as const;
const STAT_WINDOW = 60;
const STAT_PERIOD_MS = 1000;
const STAT_MAX_FRAME_S = 0.25;
const LANE_LINES = 5;

// Colour token per stage column (index-based variation only through tokens).
const STAGE_TOKEN: Record<Stage, [string, string]> = {
  sources: ["--state-opportunity", "#3f86f5"],
  book: ["--bruma", "#7e93a3"],
  strategy: ["--bruma", "#7e93a3"],
  risk: ["--state-pending", "#bf7a00"],
  execution: ["--state-position", "#0e9f88"],
  ledger: ["--niebla", "#c9d4dc"],
};
export const COLUMN_OPACITY = 0.2;
export const COLUMN_OPACITY_DIM = 0.1;
// Stage labels hang a little above the column top so tall nodes do not run into them.
export const LABEL_LIFT = 1.12;
export const GRID_OPACITY = 0.8;
const GRID_TOKEN: [string, string] = ["--bruma", "#7e93a3"];
const GRID_DIM = 0.55; // multiplies the token colour: a visible but quiet floor

function readToken(name: string, fallback: string): string {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v !== "" ? v : fallback;
  } catch {
    return fallback;
  }
}

export function statsEnabled(): boolean {
  try {
    return import.meta.env.DEV === true || new URLSearchParams(window.location.search).get("stats") === "1";
  } catch {
    return false;
  }
}

function useDocumentHidden(): boolean {
  const [hidden, setHidden] = useState(() => (typeof document !== "undefined" ? document.hidden : false));
  useEffect(() => {
    const onChange = (): void => setHidden(document.hidden);
    document.addEventListener("visibilitychange", onChange);
    onChange();
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  return hidden;
}

// Median of the filled part of a ring of frame times (ms). Allocates; call it
// at most once per second, never from useFrame.
function median(ring: Float64Array, filled: number): number {
  if (filled === 0) return 0;
  const a = Array.from(ring.subarray(0, filled)).sort((x, y) => x - y);
  const m = a.length >> 1;
  return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
}

interface ContentsProps {
  columnX: readonly number[];
  extents: SceneExtents;
  bounds: CameraBounds;
  active: boolean;
  reducedMotion: boolean;
  stats: boolean;
  labelRefs: RefObject<(HTMLLIElement | null)[]>;
  containerRef: RefObject<HTMLDivElement | null>;
  onContextLost: () => void;
  // Called with the api when it is (re)created, and with null on unmount or
  // before a new api replaces it (only when the camera/bounds identity changed).
  onReady?: (api: SceneApi | null) => void;
  children?: ReactNode;
}

function SceneContents({ columnX, extents, bounds, active, reducedMotion, stats, labelRefs, containerRef, onContextLost, onReady, children }: ContentsProps) {
  const gl = useThree((s) => s.gl);
  const camera = useThree((s) => s.camera);
  const invalidate = useThree((s) => s.invalidate);
  const size = useThree((s) => s.size);

  const activeRef = useRef(active);
  activeRef.current = active;
  const sizeRef = useRef(size);
  sizeRef.current = size;
  const onReadyRef = useRef(onReady);
  onReadyRef.current = onReady;
  const lostRef = useRef(onContextLost);
  lostRef.current = onContextLost;
  const controlsRef = useRef<OrbitControls | null>(null);
  // Last pose and whether the user chose it: survives a controls rebuild (bounds change).
  const lastPoseRef = useRef<Pose | null>(null);
  const userMovedRef = useRef(false);
  const frameMs = useMemo(() => new Float64Array(STAT_WINDOW), []);
  const frames = useRef({ n: 0 });
  const tmp = useMemo(() => new Vector3(), []);

  // Tokens are read once at mount.
  const tokens = useMemo(() => {
    const bg = readToken("--abismo", FALLBACK_BG);
    const colors = STAGES.map((s) => readToken(STAGE_TOKEN[s][0], STAGE_TOKEN[s][1]));
    return { bg, colors, line: readToken(GRID_TOKEN[0], GRID_TOKEN[1]) };
  }, []);

  const requestRender = useCallback((): void => {
    if (activeRef.current) invalidate();
  }, [invalidate]);

  // Project each column's top centre to screen space (DOM labels). Runs per
  // camera change / resize, reusing one Vector3.
  const updateLabels = useCallback((): void => {
    const items = labelRefs.current;
    const { width, height } = sizeRef.current;
    camera.updateMatrixWorld();
    for (let i = 0; i < STAGES.length; i++) {
      const li = items[i];
      if (!li) continue;
      const x = columnX[i];
      if (x === undefined || !Number.isFinite(x)) {
        li.style.opacity = "0"; // never visibility:hidden: the items stay in the accessibility tree
        continue;
      }
      tmp.set(x, extents.height * LABEL_LIFT, 0).project(camera);
      const visible = tmp.z > -1 && tmp.z < 1;
      li.style.opacity = visible ? "1" : "0";
      if (visible) li.style.transform = `translate(${(tmp.x * 0.5 + 0.5) * width}px, ${(-tmp.y * 0.5 + 0.5) * height}px) translate(-50%, -100%)`;
    }
  }, [camera, columnX, extents.height, labelRefs, tmp]);
  const updateLabelsRef = useRef(updateLabels);
  updateLabelsRef.current = updateLabels;

  // Geometries and materials: created once per input, disposed on unmount.
  const planeGeometry = useMemo(() => new PlaneGeometry(1, 1), []);
  const columnMaterials = useMemo(
    () =>
      STAGES.map(
        (stage, i) =>
          new MeshBasicMaterial({
            color: new Color(tokens.colors[i]),
            transparent: true,
            opacity: STAGE_NOTE[stage] ? COLUMN_OPACITY_DIM : COLUMN_OPACITY,
            side: DoubleSide,
            depthWrite: false,
          }),
      ),
    [tokens],
  );
  const lineMaterial = useMemo(() => new LineBasicMaterial({ color: new Color(tokens.line).multiplyScalar(GRID_DIM), transparent: true, opacity: GRID_OPACITY }), [tokens]);
  const gridGeometry = useMemo(() => {
    const finite = columnX.filter(Number.isFinite);
    const xs = finite.length > 0 ? finite : [0];
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const gap = xs.length > 1 ? (maxX - minX) / (xs.length - 1) : 10;
    const x0 = minX - gap / 2;
    const x1 = maxX + gap / 2;
    const half = extents.depth / 2;
    const pts: number[] = [];
    for (let i = 0; i < LANE_LINES; i++) {
      const z = -half + (extents.depth * i) / (LANE_LINES - 1);
      pts.push(x0, 0, z, x1, 0, z); // lane separators along X
    }
    for (let i = 0; i < xs.length - 1; i++) {
      const x = (xs[i] + xs[i + 1]) / 2;
      pts.push(x, 0, -half, x, 0, half); // stage boundaries along Z
    }
    pts.push(x0, 0, -half, x0, 0, half, x1, 0, -half, x1, 0, half);
    const g = new BufferGeometry();
    g.setAttribute("position", new Float32BufferAttribute(pts, 3));
    return g;
  }, [columnX, extents.depth]);
  useEffect(() => () => planeGeometry.dispose(), [planeGeometry]);
  useEffect(() => () => columnMaterials.forEach((m) => m.dispose()), [columnMaterials]);
  useEffect(() => () => lineMaterial.dispose(), [lineMaterial]);
  useEffect(() => () => gridGeometry.dispose(), [gridGeometry]);

  // Orbit controls (created in an effect so StrictMode's double mount cannot leak one).
  useEffect(() => {
    const controls = new OrbitControls(camera, gl.domElement);
    controls.enableDamping = !reducedMotion;
    controls.dampingFactor = 0.08;
    controls.autoRotate = false;
    controls.screenSpacePanning = false;
    controls.minDistance = bounds.minDistance;
    controls.maxDistance = bounds.maxDistance;
    controls.maxPolarAngle = Math.PI / 2 - 0.05;
    controls.enabled = activeRef.current;
    // Wheel zoom would trap the page scroll over the canvas: it only zooms for a
    // Ctrl/Cmd wheel (also a trackpad pinch) or while the element holding the
    // canvas has focus. Decided per wheel event, in the capture phase so it runs
    // before OrbitControls' own wheel handler; nothing per frame.
    controls.enableZoom = false;
    const el = gl.domElement;
    const onWheel = (e: WheelEvent): void => {
      const a = document.activeElement;
      const focused = a !== null && a !== document.body && a.contains(el);
      controls.enableZoom = e.ctrlKey || e.metaKey || focused;
    };
    el.addEventListener("wheel", onWheel, { capture: true });
    const perspective = camera as PerspectiveCamera;
    if (perspective.isPerspectiveCamera) {
      perspective.far = bounds.maxDistance * 4; // keep in sync with the bounds
      perspective.updateProjectionMatrix();
    }
    // First mount: home. Bounds change: keep the user's pose clamped to the new
    // bounds, or follow the new home when the user never moved the camera.
    const start = reframe(lastPoseRef.current, userMovedRef.current, bounds);
    camera.position.set(start.position.x, start.position.y, start.position.z);
    controls.target.set(start.target.x, start.target.y, start.target.z);
    controls.update();
    const remember = (): void => {
      lastPoseRef.current = { position: { x: camera.position.x, y: camera.position.y, z: camera.position.z }, target: { x: controls.target.x, y: controls.target.y, z: controls.target.z } };
    };
    remember();
    const onStart = (): void => {
      userMovedRef.current = true; // pointer drag, wheel or touch begins
    };
    controls.addEventListener("start", onStart);
    const onChange = (): void => {
      const t = controls.target;
      const p = camera.position;
      // Keep the orbit target inside the pan box, moving the camera with it.
      const nx = Math.min(bounds.panMax.x, Math.max(bounds.panMin.x, t.x));
      const ny = Math.min(bounds.panMax.y, Math.max(bounds.panMin.y, t.y));
      const nz = Math.min(bounds.panMax.z, Math.max(bounds.panMin.z, t.z));
      if (nx !== t.x || ny !== t.y || nz !== t.z) {
        p.set(p.x + nx - t.x, p.y + ny - t.y, p.z + nz - t.z);
        t.set(nx, ny, nz);
      }
      if (p.y < bounds.minY) {
        const c = clampCamera(p, bounds, t); // rare: a floor hit
        p.set(c.x, c.y, c.z);
      }
      remember();
      updateLabelsRef.current();
      requestRender();
    };
    controls.addEventListener("change", onChange);
    controlsRef.current = controls;
    updateLabelsRef.current();
    return () => {
      el.removeEventListener("wheel", onWheel, { capture: true });
      controls.removeEventListener("change", onChange);
      controls.removeEventListener("start", onStart);
      controls.dispose();
      if (controlsRef.current === controls) controlsRef.current = null;
    };
  }, [camera, gl, bounds, requestRender]); // reducedMotion handled below, no pose reset

  useEffect(() => {
    if (controlsRef.current) controlsRef.current.enableDamping = !reducedMotion;
  }, [reducedMotion]);

  // Hidden/paused: controls off. Visible again: exactly one invalidate.
  useEffect(() => {
    if (controlsRef.current) controlsRef.current.enabled = active;
    if (!active) return;
    // The Canvas applies frameloop "demand" after this effect runs and invalidate is
    // a no-op while it is still "never", so ask for the frame on the next tick.
    const id = window.requestAnimationFrame(() => invalidate());
    return () => window.cancelAnimationFrame(id);
  }, [active, invalidate]);

  // Labels follow the canvas size and the column positions.
  useEffect(() => {
    updateLabels();
  }, [updateLabels, size]);

  // Context loss: keep the page alive, tell the parent, re-render on restore.
  useEffect(() => {
    const el = gl.domElement;
    const lost = (e: Event): void => {
      e.preventDefault(); // allows webglcontextrestored
      lostRef.current();
    };
    const restored = (): void => invalidate();
    el.addEventListener("webglcontextlost", lost);
    el.addEventListener("webglcontextrestored", restored);
    return () => {
      el.removeEventListener("webglcontextlost", lost);
      el.removeEventListener("webglcontextrestored", restored);
    };
  }, [gl, invalidate]);

  // Public API for later tasks (keyboard, GSAP, nodes, pulses).
  useEffect(() => {
    const api: SceneApi = {
      invalidate: requestRender,
      focus(pose) {
        const c = controlsRef.current;
        if (!c) return;
        const target = pose?.target;
        const t: Vec3 = {
          x: Number.isFinite(target?.x) ? Math.min(bounds.panMax.x, Math.max(bounds.panMin.x, target.x)) : bounds.target.x,
          y: Number.isFinite(target?.y) ? Math.min(bounds.panMax.y, Math.max(bounds.panMin.y, target.y)) : bounds.target.y,
          z: Number.isFinite(target?.z) ? Math.min(bounds.panMax.z, Math.max(bounds.panMin.z, target.z)) : bounds.target.z,
        };
        const p = clampCamera(pose?.position, bounds, t);
        c.target.set(t.x, t.y, t.z);
        camera.position.set(p.x, p.y, p.z);
        c.update();
        lastPoseRef.current = api.getPose();
        updateLabelsRef.current();
        requestRender();
      },
      home() {
        userMovedRef.current = false;
        api.focus({ position: bounds.home, target: bounds.target });
      },
      setUserMoved(moved) {
        userMovedRef.current = moved;
      },
      getPose() {
        const t = controlsRef.current?.target ?? bounds.target;
        return { position: { x: camera.position.x, y: camera.position.y, z: camera.position.z }, target: { x: t.x, y: t.y, z: t.z } };
      },
    };
    onReadyRef.current?.(api);
    return () => onReadyRef.current?.(null);
  }, [camera, bounds, requestRender]);

  // Debug stats on the container, at most once per second, only when enabled.
  useEffect(() => {
    if (!stats) return;
    const id = window.setInterval(() => {
      const el = containerRef.current;
      if (!el) return;
      el.dataset.drawCalls = String(gl.info.render.calls);
      el.dataset.geometries = String(gl.info.memory.geometries);
      el.dataset.textures = String(gl.info.memory.textures);
      el.dataset.frameMs = median(frameMs, Math.min(frames.current.n, STAT_WINDOW)).toFixed(2);
    }, STAT_PERIOD_MS);
    return () => window.clearInterval(id);
  }, [stats, gl, containerRef, frameMs]);

  useFrame((_state, delta) => {
    controlsRef.current?.update(delta);
    // A demand loop's first frame after an idle gap carries the whole gap: not a frame time.
    if (delta < STAT_MAX_FRAME_S) {
      frameMs[frames.current.n % STAT_WINDOW] = delta * 1000;
      frames.current.n++;
    }
  });

  const w = Math.max(extents.depth * 1.1, 1);
  const h = Math.max(extents.height * 1.1, 1);
  return (
    <>
      <color attach="background" args={[tokens.bg]} />
      {STAGES.map((stage, i) =>
        Number.isFinite(columnX[i]) ? (
          <mesh
            key={stage}
            name={`column-${stage}`}
            geometry={planeGeometry}
            material={columnMaterials[i]}
            position={[columnX[i], extents.height / 2, 0]}
            rotation={[0, Math.PI / 2, 0]}
            scale={[w, h, 1]}
            dispose={null}
          />
        ) : null,
      )}
      <lineSegments name="lane-grid" geometry={gridGeometry} material={lineMaterial} dispose={null} />
      {children}
    </>
  );
}

function StageLabels({ refs }: { refs: RefObject<(HTMLLIElement | null)[]> }) {
  return (
    <ol className="scene3d-labels" aria-label="Etapas del pipeline">
      {STAGES.map((stage, i) => (
        <li
          key={stage}
          ref={(el) => {
            refs.current[i] = el;
          }}
          style={{ opacity: 0 }}
        >
          <span>{STAGE_LABELS[stage]}</span>
          {STAGE_NOTE[stage] ? <small>{STAGE_NOTE[stage]}</small> : null}
        </li>
      ))}
    </ol>
  );
}

export default function Scene3D({ columnX, extents, reducedMotion, paused = false, label, aspect, onContextLost, onReady, children }: Scene3DProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const labelRefs = useRef<(HTMLLIElement | null)[]>([]);
  const hidden = useDocumentHidden();
  const active = !paused && !hidden;
  const stats = useMemo(statsEnabled, []);
  const key = columnX.join(",");
  // The columns' identity may change every render; their values are the key.
  /* eslint-disable react-hooks/exhaustive-deps */
  const cols = useMemo(() => columnX.slice(), [key]);
  const ext = useMemo(() => ({ width: extents.width, depth: extents.depth, height: extents.height }), [extents.width, extents.depth, extents.height]);
  /* eslint-enable react-hooks/exhaustive-deps */
  const bounds = useMemo(() => cameraBoundsFor({ columnX: cols, extents: ext, aspect }), [cols, ext, aspect]);
  const camera = useMemo(
    () => ({ fov: CAMERA_FOV_DEG, near: 0.1, far: bounds.maxDistance * 4, position: [bounds.home.x, bounds.home.y, bounds.home.z] as [number, number, number] }),
    [bounds],
  );
  return (
    <div ref={containerRef} className="scene3d" data-active={active ? "true" : "false"}>
      <div className="scene3d__canvas" role={label !== undefined ? "img" : undefined} aria-label={label}>
      <Canvas frameloop={active ? "demand" : "never"} dpr={DPR} gl={GL_PROPS} camera={camera}>
        <SceneContents
          columnX={cols}
          extents={ext}
          bounds={bounds}
          active={active}
          reducedMotion={reducedMotion}
          stats={stats}
          labelRefs={labelRefs}
          containerRef={containerRef}
          onContextLost={onContextLost}
          onReady={onReady}
        >
          {children}
        </SceneContents>
      </Canvas>
      </div>
      <StageLabels refs={labelRefs} />
    </div>
  );
}

