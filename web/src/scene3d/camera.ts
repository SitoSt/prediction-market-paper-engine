// Pure camera maths for the 3D scene: plain objects, no three import, no clock.
// Distances are measured to the orbit target; the camera never goes under the
// floor (y >= minY) and the orbit target is confined to a pan box.

export interface Vec3 {
  x: number;
  y: number;
  z: number;
}

export interface Pose {
  position: Vec3;
  target: Vec3;
}

export interface CameraBounds {
  target: Vec3; // default orbit target (scene centre)
  home: Vec3; // default camera position
  minDistance: number;
  maxDistance: number;
  minY: number; // the camera stays at or above this height
  panMin: Vec3; // the orbit target stays inside this box
  panMax: Vec3;
}

export interface CameraLayout {
  columnX: readonly number[];
  extents: { width: number; depth: number; height: number };
  aspect?: number; // stage width / height, used to fit the home distance (default DEFAULT_ASPECT)
}

export const DEFAULT_ASPECT = 2;
const MIN_ASPECT = 0.5;
const MAX_ASPECT = 2.5;

// Stage aspect rounded to half steps in [0.5, 2.5]: the home pose depends on it,
// so a window resize only moves the camera when it crosses a step.
export function quantizeAspect(width: number, height: number): number {
  if (!(width > 0) || !(height > 0) || !fin(width) || !fin(height)) return DEFAULT_ASPECT;
  return clamp(Math.round((width / height) * 2) / 2, MIN_ASPECT, MAX_ASPECT);
}

export const DEFAULT_LAYOUT: CameraLayout = {
  columnX: [-25, -15, -5, 5, 15, 25],
  extents: { width: 60, depth: 16, height: 10 },
};

export const CAMERA_FOV_DEG = 45;
const FIT_MARGIN = 1.06; // breathing room around the fitted scene box
const LABEL_HEADROOM = 1.3; // stage labels sit above the column tops
const AZIMUTH = (-36 * Math.PI) / 180; // 3/4 view: the six columns read as separate planes in a staircase
const ELEVATION = (36 * Math.PI) / 180;
const MIN_DISTANCE = 4;
const MAX_FACTOR = 2.4; // maxDistance relative to the home distance
const MIN_Y = 0.5;
const FOCUS_FACTOR = 0.3; // focus distance relative to the home distance
const PAN_MARGIN = 0.25; // fraction of each extent the target may leave the scene

const fin = (n: number): boolean => Number.isFinite(n);
const finV = (v: Vec3 | undefined | null): v is Vec3 => !!v && fin(v.x) && fin(v.y) && fin(v.z);
const clamp = (n: number, lo: number, hi: number): number => Math.min(hi, Math.max(lo, n));
const copy = (v: Vec3): Vec3 => ({ x: v.x, y: v.y, z: v.z });

function sanitize(layout: CameraLayout): { minX: number; maxX: number; count: number; depth: number; height: number } {
  const xs = (Array.isArray(layout?.columnX) ? layout.columnX : []).filter(fin);
  const cols = xs.length > 0 ? xs : DEFAULT_LAYOUT.columnX;
  const ext = layout?.extents;
  const pos = (n: unknown, d: number): number => (typeof n === "number" && fin(n) && n > 0 ? n : d);
  return {
    minX: Math.min(...cols),
    maxX: Math.max(...cols),
    count: cols.length,
    depth: pos(ext?.depth, DEFAULT_LAYOUT.extents.depth),
    height: pos(ext?.height, DEFAULT_LAYOUT.extents.height),
  };
}

// Smallest distance along the home direction at which the scene box (columns,
// lanes, floor to the label headroom) fits the view of a stage of this aspect:
// every corner must satisfy |side| <= tan(half fov) * (distance - toward-camera).
function fitDistance(halfW: number, halfD: number, height: number, targetY: number, aspect: number): number {
  const tanY = Math.tan((CAMERA_FOV_DEG * Math.PI) / 360);
  const tanX = tanY * aspect;
  const dir = { x: Math.sin(AZIMUTH) * Math.cos(ELEVATION), y: Math.sin(ELEVATION), z: Math.cos(AZIMUTH) * Math.cos(ELEVATION) };
  const right = { x: Math.cos(AZIMUTH), y: 0, z: -Math.sin(AZIMUTH) };
  const up = { x: -Math.sin(ELEVATION) * Math.sin(AZIMUTH), y: Math.cos(ELEVATION), z: -Math.sin(ELEVATION) * Math.cos(AZIMUTH) };
  let need = 0;
  for (const sx of [-1, 1]) {
    for (const y of [-targetY, height * LABEL_HEADROOM - targetY]) {
      for (const sz of [-1, 1]) {
        const c = { x: sx * halfW, y, z: sz * halfD };
        const toward = c.x * dir.x + c.y * dir.y + c.z * dir.z;
        const side = Math.abs(c.x * right.x + c.z * right.z);
        const rise = Math.abs(c.x * up.x + c.y * up.y + c.z * up.z);
        need = Math.max(need, side / tanX + toward, rise / tanY + toward);
      }
    }
  }
  return need * FIT_MARGIN;
}

export function cameraBoundsFor(layout: CameraLayout): CameraBounds {
  const s = sanitize(layout);
  const gap = s.count > 1 && s.maxX > s.minX ? (s.maxX - s.minX) / (s.count - 1) : 10;
  const halfX = Math.max((s.maxX - s.minX) / 2 + gap / 2, 1);
  const halfW = Math.max(halfX, fin(layout?.extents?.width) && layout.extents.width > 0 ? layout.extents.width / 2 : 0);
  const cx = (s.minX + s.maxX) / 2;
  const target: Vec3 = { x: cx, y: s.height * 0.12, z: 0 };
  const aspect = typeof layout?.aspect === "number" && fin(layout.aspect) && layout.aspect > 0 ? clamp(layout.aspect, MIN_ASPECT, MAX_ASPECT) : DEFAULT_ASPECT;
  const homeDist = Math.max(MIN_DISTANCE * 2, fitDistance(halfW, s.depth / 2, s.height, target.y, aspect));
  const home: Vec3 = {
    x: target.x + homeDist * Math.cos(ELEVATION) * Math.sin(AZIMUTH),
    y: target.y + homeDist * Math.sin(ELEVATION),
    z: target.z + homeDist * Math.cos(ELEVATION) * Math.cos(AZIMUTH),
  };
  return {
    target,
    home,
    minDistance: MIN_DISTANCE,
    maxDistance: homeDist * MAX_FACTOR,
    minY: MIN_Y,
    panMin: { x: cx - halfW * (1 + PAN_MARGIN), y: 0, z: (-s.depth / 2) * (1 + PAN_MARGIN) },
    panMax: { x: cx + halfW * (1 + PAN_MARGIN), y: s.height * (1 + PAN_MARGIN), z: (s.depth / 2) * (1 + PAN_MARGIN) },
  };
}

// A camera position inside the distance limits and not under the floor.
// Non-finite input gives the home position. Does not mutate its arguments.
export function clampCamera(position: Vec3, bounds: CameraBounds, target: Vec3 = bounds.target): Vec3 {
  if (!finV(position) || !finV(target)) return copy(bounds.home);
  let dx = position.x - target.x;
  let dy = position.y - target.y;
  let dz = position.z - target.z;
  let d = Math.hypot(dx, dy, dz);
  if (d === 0) {
    dx = bounds.home.x - bounds.target.x;
    dy = bounds.home.y - bounds.target.y;
    dz = bounds.home.z - bounds.target.z;
    d = Math.hypot(dx, dy, dz) || 1;
  }
  const want = clamp(d, bounds.minDistance, bounds.maxDistance);
  const k = want / d;
  dx *= k;
  dy *= k;
  dz *= k;
  const floorDy = bounds.minY - target.y;
  if (dy < floorDy) {
    // Raise to the floor, keeping the distance: shrink the horizontal part.
    dy = floorDy;
    const h = Math.sqrt(Math.max(0, want * want - dy * dy));
    let hx = dx;
    let hz = dz;
    let hl = Math.hypot(hx, hz);
    if (hl === 0) {
      hx = bounds.home.x - bounds.target.x;
      hz = bounds.home.z - bounds.target.z;
      hl = Math.hypot(hx, hz) || 1;
    }
    dx = (hx / hl) * h;
    dz = (hz / hl) * h;
  }
  return { x: target.x + dx, y: target.y + dy, z: target.z + dz };
}

export function homePose(layout: CameraLayout): Pose {
  const b = cameraBoundsFor(layout);
  return { position: copy(b.home), target: copy(b.target) };
}

// A pose looking at `node` from the home direction, inside every bound.
// A non-finite node gives the home pose.
export function focusTarget(node: Vec3, bounds: CameraBounds): Pose {
  if (!finV(node)) return { position: copy(bounds.home), target: copy(bounds.target) };
  const target: Vec3 = {
    x: clamp(node.x, bounds.panMin.x, bounds.panMax.x),
    y: clamp(node.y, bounds.panMin.y, bounds.panMax.y),
    z: clamp(node.z, bounds.panMin.z, bounds.panMax.z),
  };
  const hx = bounds.home.x - bounds.target.x;
  const hy = bounds.home.y - bounds.target.y;
  const hz = bounds.home.z - bounds.target.z;
  const hd = Math.hypot(hx, hy, hz) || 1;
  const dist = clamp(hd * FOCUS_FACTOR, bounds.minDistance, bounds.maxDistance);
  const raw: Vec3 = { x: target.x + (hx / hd) * dist, y: target.y + (hy / hd) * dist, z: target.z + (hz / hd) * dist };
  return { position: clampCamera(raw, bounds, target), target };
}

// Pose to use when the bounds changed (e.g. the lane set grew): a camera the
// user has not touched follows the new home; one they moved keeps its pose,
// clamped to the new distance limits, floor and pan box.
export function reframe(current: Pose | null, userMoved: boolean, bounds: CameraBounds): Pose {
  if (!current || !userMoved || !finV(current.position) || !finV(current.target)) return { position: copy(bounds.home), target: copy(bounds.target) };
  const target: Vec3 = {
    x: clamp(current.target.x, bounds.panMin.x, bounds.panMax.x),
    y: clamp(current.target.y, bounds.panMin.y, bounds.panMax.y),
    z: clamp(current.target.z, bounds.panMin.z, bounds.panMax.z),
  };
  return { position: clampCamera(current.position, bounds, target), target };
}
