// (File is PulseLayer.tsx, not Pulses.tsx: on case-insensitive file systems "./Pulses" would resolve to pulses.ts.)
// Pipeline pulses: ONE Points object (one draw call) over a FIXED-size buffer
// (POOL_SIZE points), drawn with a ShaderMaterial. Flow pulses are soft round
// dots travelling between stage columns; reject bursts are expanding RINGS at
// the Risk column (a different shape, not only a different colour). Pulses show
// the activity of the pipeline as a whole, not one asset's journey.
//
// Data flow per frame (useFrame, with delta): PulseFeeder turns new pipeline
// events into pulses (its own 30/s budget); RejectWatcher turns new rejected
// decisions into reject bursts, with a SEPARATE budget of REJECT_BURSTS_PER_SECOND
// (the feeder exposes no limiter); bursts over that budget are counted in the
// reported `merged`. Then the pool is stepped and written into preallocated
// Float32 attributes; drawRange = active count. A frame is requested only
// while pulses are active or new data arrived: nothing runs when idle.
//
// Pulse y/z: the pool writes y = z = 0; this component then sets y/z to the
// `y`/`z` props (y is required: the scene centre line, extents.height / 2; z defaults to 0).
//
// Reduced motion: the Points object is not visible and the pool is not
// stepped (it is emptied every frame); counters and labels keep working.
//
// Rules: uniforms are mutated through `.value` (never replaced), attributes use
// DynamicDrawUsage, nothing is created inside useFrame, geometry and material
// are disposed on unmount, frustumCulled = false (the buffer moves).

import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import { NormalBlending, BufferGeometry, Color, DynamicDrawUsage, Float32BufferAttribute, ShaderMaterial, Vector3 } from "three";
import type { FeedState } from "../store";
import { POOL_SIZE, PulseFeeder, PulsePool, RISK_INDEX } from "./pulses";
import { RejectLabelController } from "./RejectLabels";
import { RejectWatcher } from "./rejects";
import type { SceneApi } from "./Scene3D";

export const REJECT_BURSTS_PER_SECOND = 5;
// A frame gap longer than this (hidden tab, Space pause) fast-forwards the feeders.
export const RESUME_GAP_MS = 1000;
const STATS_PERIOD_MS = 250;
const MAX_LABELS_PER_POLL = 3;
const FALLBACK_FLOW = "#c9d4dc"; // Niebla
const FALLBACK_REJECT = "#f0566e"; // Rechazo

export interface PulseStatsValue {
  merged: number;
  possiblyLost: number;
  active: number;
}

export interface PulsesProps {
  state: FeedState;
  columnX: readonly number[];
  api: SceneApi | null;
  reducedMotion: boolean;
  paused?: boolean; // Space pause: when it ends the backlog is skipped, not replayed as a burst
  clock?: () => number; // ms; default performance.now
  onStats?: (s: PulseStatsValue) => void;
  y: number; // REQUIRED height of the pulse lane: parents pass extents.height / 2
  z?: number;
  labels?: RejectLabelController; // DOM labels fed with the reason codes; anchored over the Risk column
  labelY?: number; // world height of the label anchor; default 2 * y = extents.height (the column top) when y is height / 2
}

export const FLOW_ALPHA_MIN = 0.2;
export const FLOW_ALPHA_MAX = 0.55; // a soft glow, never an opaque dot

export const VERTEX_SHADER = /* glsl */ `
attribute float aIntensity;
attribute float aKind;
attribute float aProgress;
uniform float uPixelRatio;
uniform float uScale;
uniform float uMaxPoint;
varying float vKind;
varying float vProgress;
varying float vIntensity;
void main() {
  vKind = aKind;
  vProgress = aProgress;
  vIntensity = aIntensity;
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  // world diameter: flow dots 0.4..0.8, reject rings grow 1.5 -> 6.5
  float world = aKind > 0.5 ? 1.5 + 5.0 * aProgress : 0.4 + 0.4 * aIntensity;
  gl_PointSize = min(max(world * uScale * uPixelRatio / max(-mv.z, 0.001), 1.0), uMaxPoint);
  gl_Position = projectionMatrix * mv;
}
`;

export const FRAGMENT_SHADER = /* glsl */ `
uniform vec3 uFlowColor;
uniform vec3 uRejectColor;
varying float vKind;
varying float vProgress;
varying float vIntensity;
void main() {
  float r = length(gl_PointCoord - vec2(0.5)) * 2.0;
  float a;
  vec3 c;
  if (vKind > 0.5) {
    a = smoothstep(0.6, 0.74, r) * (1.0 - smoothstep(0.88, 1.0, r)) * (1.0 - vProgress);
    c = uRejectColor;
  } else {
    a = pow(1.0 - min(r, 1.0), 1.5) * (${FLOW_ALPHA_MIN.toFixed(2)} + (${FLOW_ALPHA_MAX.toFixed(2)} - ${FLOW_ALPHA_MIN.toFixed(2)}) * vIntensity);
    c = uFlowColor;
  }
  if (a < 0.01) discard;
  gl_FragColor = vec4(c, a);
  #include <colorspace_fragment>
}
`;

function readToken(name: string, fallback: string): string {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v !== "" ? v : fallback;
  } catch {
    return fallback;
  }
}

// Pure helper: should the loop resync after this gap? (first frame never does.)
// A gap only counts as a stall when the previous frame left pulses animating
// (the loop was expected to keep running): the demand loop is legitimately
// idle between data arrivals, and a new event after a quiet second is real.
export function isResumeGap(lastNow: number, now: number, wasAnimating: boolean): boolean {
  return wasAnimating && lastNow >= 0 && now - lastNow > RESUME_GAP_MS;
}

const NO_REJECTS: readonly never[] = [];
const defaultClock = (): number => performance.now();

export default function Pulses({ state, columnX, api, reducedMotion, paused = false, clock = defaultClock, onStats, y, z = 0, labels, labelY }: PulsesProps) {
  const camera = useThree((s) => s.camera);
  const size = useThree((s) => s.size);
  const dpr = useThree((s) => s.viewport.dpr);

  const pool = useMemo(() => new PulsePool(), []);
  const feeder = useMemo(() => new PulseFeeder(), []);
  const watcher = useMemo(() => new RejectWatcher(), []);
  const gl = useThree((s) => s.gl);
  const projected = useMemo(() => new Vector3(), []);

  const geometry = useMemo(() => {
    const g = new BufferGeometry();
    const names: [string, number][] = [
      ["position", 3],
      ["aIntensity", 1],
      ["aKind", 1],
      ["aProgress", 1],
    ];
    for (const [name, n] of names) {
      const attr = new Float32BufferAttribute(new Float32Array(POOL_SIZE * n), n);
      attr.setUsage(DynamicDrawUsage);
      g.setAttribute(name, attr);
    }
    g.setDrawRange(0, 0);
    return g;
  }, []);

  const material = useMemo(
    () =>
      new ShaderMaterial({
        vertexShader: VERTEX_SHADER,
        fragmentShader: FRAGMENT_SHADER,
        uniforms: {
          uPixelRatio: { value: 1 },
          uScale: { value: 1 },
          uMaxPoint: { value: 64 },
          uFlowColor: { value: new Color(readToken("--niebla", FALLBACK_FLOW)) },
          uRejectColor: { value: new Color(readToken("--state-rejection", FALLBACK_REJECT)) },
        },
        transparent: true,
        depthWrite: false,
        blending: NormalBlending,
      }),
    [],
  );

  // Latest props for the frame loop (no re-subscribing, no closures per frame).
  const live = useRef({ state, columnX, api, reducedMotion, paused, clock, onStats, y, z, labels, labelY: labelY ?? y * 2, size });
  live.current = { state, columnX, api, reducedMotion, paused, clock, onStats, y, z, labels, labelY: labelY ?? y * 2, size };
  const bookkeeping = useRef({ suspended: false, wasAnimating: false, lastNow: -1, tokens: REJECT_BURSTS_PER_SECOND, rejectMerged: 0, lastStats: -Infinity, sentMerged: -1, sentLost: -1, sentActive: -1 });
  const frameAttrs = useMemo(
    () => ({
      position: geometry.getAttribute("position") as Float32BufferAttribute,
      intensity: geometry.getAttribute("aIntensity") as Float32BufferAttribute,
      kind: geometry.getAttribute("aKind") as Float32BufferAttribute,
      progress: geometry.getAttribute("aProgress") as Float32BufferAttribute,
      out: { intensity: geometry.getAttribute("aIntensity").array as Float32Array, kind: geometry.getAttribute("aKind").array as Float32Array, progress: geometry.getAttribute("aProgress").array as Float32Array },
    }),
    [geometry],
  );

  // Largest point size the GPU supports, read once (fallback 64).
  useEffect(() => {
    let max = 64;
    try {
      const ctx = gl.getContext?.() as WebGLRenderingContext | undefined;
      const range = ctx?.getParameter(ctx.ALIASED_POINT_SIZE_RANGE) as ArrayLike<number> | null | undefined;
      if (range && Number.isFinite(range[1]) && range[1] > 0) max = range[1];
    } catch {
      /* keep the fallback */
    }
    material.uniforms.uMaxPoint.value = max;
  }, [gl, material]);

  // Pixel ratio and point-size scale (pixels per world unit at distance 1).
  useEffect(() => {
    const u = material.uniforms;
    u.uPixelRatio.value = dpr > 0 ? dpr : 1;
    const fov = (camera as { fov?: number }).fov;
    const tan = Math.tan(((Number.isFinite(fov) ? (fov as number) : 45) * Math.PI) / 360);
    u.uScale.value = size.height > 0 ? size.height / (2 * tan) : 1;
    live.current.api?.invalidate();
  }, [material, dpr, size.height, camera]);

  // Pause and hidden tab suspend the loop; remember it so the first frame back
  // fast-forwards instead of replaying everything that arrived meanwhile.
  useEffect(() => {
    if (paused) bookkeeping.current.suspended = true;
  }, [paused]);
  useEffect(() => {
    const onChange = () => {
      if (document.hidden) bookkeeping.current.suspended = true;
    };
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);

  // New data arrived: ask for a frame (nothing runs while idle).
  useEffect(() => {
    api?.invalidate();
  }, [state, api]);

  useEffect(() => {
    return () => {
      pool.reset();
      geometry.dispose();
      material.dispose();
    };
  }, [pool, geometry, material]);

  useFrame((_s, delta) => {
    const L = live.current;
    const bk = bookkeeping.current;
    const now = L.clock();
    if (L.labels) L.labels.reducedMotion = L.reducedMotion;

    // Resuming after a long gap (hidden tab, pause): skip the backlog silently.
    const resumed = (bk.suspended && !live.current.paused && !document.hidden) || isResumeGap(bk.lastNow, now, bk.wasAnimating);
    if (resumed) {
      bk.suspended = false;
      feeder.resync(L.state, now);
      watcher.resync(L.state);
      L.labels?.clear();
      bk.tokens = REJECT_BURSTS_PER_SECOND;
    } else {
      feeder.feed(L.state, now, pool);
    }

    // Rejection bursts: own budget, refilled with the clock.
    const dt = bk.lastNow < 0 ? 0 : Math.max(0, (now - bk.lastNow) / 1000);
    bk.lastNow = now;
    bk.tokens = Math.min(REJECT_BURSTS_PER_SECOND, bk.tokens + dt * REJECT_BURSTS_PER_SECOND);
    const rejects = resumed ? NO_REJECTS : watcher.poll(L.state);
    for (let i = 0; i < rejects.length; i++) {
      if (bk.tokens >= 1) {
        bk.tokens -= 1;
        pool.spawn({ stageIndex: RISK_INDEX, intensity: 1, kind: "reject" });
      } else {
        bk.rejectMerged++;
      }
      if (L.labels && i >= rejects.length - MAX_LABELS_PER_POLL) L.labels.push(rejects[i].reasonCode);
    }

    let active: number;
    if (L.reducedMotion) {
      pool.reset(); // counters keep working; nothing animates
      active = 0;
    } else {
      active = pool.step(delta);
    }

    bk.wasAnimating = active > 0;
    const { position, intensity, kind, progress, out } = frameAttrs;
    if (active > 0) {
      const n = pool.writePositions(position.array as Float32Array, L.columnX);
      for (let i = 0; i < n; i++) {
        (position.array as Float32Array)[i * 3 + 1] = L.y;
        (position.array as Float32Array)[i * 3 + 2] = L.z;
      }
      pool.writeAttributes(out);
      position.needsUpdate = true;
      intensity.needsUpdate = true;
      kind.needsUpdate = true;
      progress.needsUpdate = true;
      geometry.setDrawRange(0, n);
      L.api?.invalidate(); // keep animating only while pulses are alive
    } else if (geometry.drawRange.count !== 0) {
      geometry.setDrawRange(0, 0);
    }

    // Project the Risk column point ONCE per frame, only while labels are visible.
    if (L.labels && L.labels.visibleCount > 0) {
      const x = L.columnX[RISK_INDEX];
      if (x !== undefined && Number.isFinite(x)) {
        camera.updateMatrixWorld();
        projected.set(x, L.labelY, L.z).project(camera);
        L.labels.anchor((projected.x * 0.5 + 0.5) * L.size.width, (-projected.y * 0.5 + 0.5) * L.size.height, projected.z < 1);
      }
    }

    if (L.onStats) {
      const merged = feeder.merged + bk.rejectMerged + watcher.skipped;
      const lost = feeder.possiblyLost;
      // Counter changes are rare and never throttled (a dropped one could not be
      // resent once frames stop); `active` changes every frame, so it is throttled.
      const counters = merged !== bk.sentMerged || lost !== bk.sentLost;
      // Going idle (active 0) is always sent: otherwise the parent keeps a stale non-zero value.
      const wentIdle = active === 0 && bk.sentActive !== 0;
      if (counters || wentIdle || (active !== bk.sentActive && now - bk.lastStats >= STATS_PERIOD_MS)) {
        bk.sentMerged = merged;
        bk.sentLost = lost;
        bk.sentActive = active;
        bk.lastStats = now;
        L.onStats({ merged, possiblyLost: lost, active });
      }
    }
  });

  return <points name="pulses" geometry={geometry} material={material} frustumCulled={false} visible={!reducedMotion} dispose={null} />;
}
