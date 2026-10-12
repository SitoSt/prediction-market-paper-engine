import { describe, expect, it } from "vitest";
import { CAMERA_FOV_DEG, cameraBoundsFor, clampCamera, focusTarget, homePose, reframe, quantizeAspect, type Vec3 } from "./camera";

const layout = { columnX: [-25, -15, -5, 5, 15, 25], extents: { width: 60, depth: 16, height: 10 } };
const bounds = cameraBoundsFor(layout);
const dist = (a: Vec3, b: Vec3): number => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
const EPS = 1e-6;

describe("clampCamera", () => {
  it("keeps the distance to the target inside [minDistance, maxDistance]", () => {
    const near = clampCamera({ x: bounds.target.x + 0.1, y: bounds.target.y + 0.1, z: bounds.target.z }, bounds);
    expect(dist(near, bounds.target)).toBeGreaterThanOrEqual(bounds.minDistance - EPS);
    const far = clampCamera({ x: 5000, y: 5000, z: 5000 }, bounds);
    expect(dist(far, bounds.target)).toBeLessThanOrEqual(bounds.maxDistance + EPS);
  });

  it("never lets the camera go under the floor, whatever the input", () => {
    for (const p of [
      { x: 0, y: -50, z: 20 },
      { x: 0, y: -0.2, z: 1 },
      { x: 30, y: 0, z: 0 },
      { x: -200, y: -300, z: 40 },
    ]) {
      const c = clampCamera(p, bounds);
      expect(c.y).toBeGreaterThanOrEqual(bounds.minY - EPS);
      const d = dist(c, bounds.target);
      expect(d).toBeGreaterThanOrEqual(bounds.minDistance - EPS);
      expect(d).toBeLessThanOrEqual(bounds.maxDistance + EPS);
    }
  });

  it("leaves an acceptable position unchanged", () => {
    const home = homePose(layout).position;
    expect(clampCamera(home, bounds)).toEqual(home);
  });

  it("does not mutate its input and is deterministic", () => {
    const p = { x: 1, y: -9, z: 3 };
    const copy = { ...p };
    const a = clampCamera(p, bounds);
    expect(p).toEqual(copy);
    expect(clampCamera(p, bounds)).toEqual(a);
  });

  it("falls back to the home position for NaN/Infinity", () => {
    const home = homePose(layout).position;
    expect(clampCamera({ x: NaN, y: 1, z: 1 }, bounds)).toEqual(home);
    expect(clampCamera({ x: 1, y: Infinity, z: 1 }, bounds)).toEqual(home);
    expect(clampCamera({ x: 1, y: 1, z: -Infinity }, bounds)).toEqual(home);
  });

  it("honours an explicit target", () => {
    const t = { x: 20, y: 2, z: 0 };
    const c = clampCamera({ x: 20.1, y: 2, z: 0 }, bounds, t);
    expect(dist(c, t)).toBeGreaterThanOrEqual(bounds.minDistance - EPS);
  });
});

describe("homePose", () => {
  it("frames all columns: the target is the scene centre, the camera is in front and above", () => {
    const h = homePose(layout);
    expect(h.target.x).toBeCloseTo(0, 6);
    expect(h.position.y).toBeGreaterThan(h.target.y);
    expect(h.position.z).toBeGreaterThan(0);
    expect(h.position.y).toBeGreaterThanOrEqual(bounds.minY);
    const d = dist(h.position, h.target);
    expect(d).toBeGreaterThanOrEqual(bounds.minDistance);
    expect(d).toBeLessThanOrEqual(bounds.maxDistance);
  });

  it("centres on off-centre columns and grows with the extents", () => {
    const shifted = homePose({ columnX: [10, 20, 30, 40, 50, 60], extents: layout.extents });
    expect(shifted.target.x).toBeCloseTo(35, 6);
    const wide = homePose({ columnX: [-50, -30, -10, 10, 30, 50], extents: layout.extents });
    expect(dist(wide.position, wide.target)).toBeGreaterThan(dist(homePose(layout).position, homePose(layout).target));
  });

  it("is deterministic and falls back to the default layout for garbage", () => {
    expect(homePose(layout)).toEqual(homePose(layout));
    const def = homePose({ columnX: [], extents: { width: NaN, depth: -1, height: Infinity } });
    expect(homePose({ columnX: [NaN, Infinity], extents: { width: NaN, depth: NaN, height: NaN } })).toEqual(def);
    for (const v of [def.position, def.target]) for (const n of [v.x, v.y, v.z]) expect(Number.isFinite(n)).toBe(true);
  });
});

describe("focusTarget", () => {
  const nodes: Vec3[] = [
    { x: 0, y: 0, z: 0 },
    { x: -25, y: 10, z: 8 },
    { x: 25, y: 5, z: -8 },
    { x: 400, y: 400, z: 400 },
    { x: -400, y: -400, z: -400 },
  ];

  it("looks at the node and stays inside every bound", () => {
    for (const n of nodes) {
      const f = focusTarget(n, bounds);
      expect(f.target.x).toBeGreaterThanOrEqual(bounds.panMin.x - EPS);
      expect(f.target.x).toBeLessThanOrEqual(bounds.panMax.x + EPS);
      expect(f.target.y).toBeGreaterThanOrEqual(bounds.panMin.y - EPS);
      expect(f.target.y).toBeLessThanOrEqual(bounds.panMax.y + EPS);
      expect(f.target.z).toBeGreaterThanOrEqual(bounds.panMin.z - EPS);
      expect(f.target.z).toBeLessThanOrEqual(bounds.panMax.z + EPS);
      expect(f.position.y).toBeGreaterThanOrEqual(bounds.minY - EPS);
      const d = dist(f.position, f.target);
      expect(d).toBeGreaterThanOrEqual(bounds.minDistance - EPS);
      expect(d).toBeLessThanOrEqual(bounds.maxDistance + EPS);
    }
    expect(focusTarget(nodes[1], bounds).target).toEqual(nodes[1]);
  });

  it("is deterministic and does not mutate the node", () => {
    const n = { x: 3, y: 2, z: 1 };
    const copy = { ...n };
    expect(focusTarget(n, bounds)).toEqual(focusTarget(n, bounds));
    expect(n).toEqual(copy);
  });

  it("falls back to the home pose for non-finite nodes", () => {
    const home = homePose(layout);
    expect(focusTarget({ x: NaN, y: 0, z: 0 }, bounds)).toEqual(home);
    expect(focusTarget({ x: 0, y: Infinity, z: 0 }, bounds)).toEqual(home);
  });
});

describe("cameraBoundsFor robustness", () => {
  it("does not throw on missing layout pieces and gives finite bounds", () => {
    for (const l of [undefined, {}, { columnX: undefined }, { columnX: [] }, { columnX: [NaN, NaN] }, { extents: undefined }] as never[]) {
      const b = cameraBoundsFor(l);
      for (const n of [b.home.x, b.home.y, b.home.z, b.maxDistance, b.panMin.x, b.panMax.x]) expect(Number.isFinite(n)).toBe(true);
    }
  });

  it("an empty or all-NaN column list behaves like the default layout", () => {
    const def = cameraBoundsFor({ columnX: [], extents: layout.extents });
    expect(cameraBoundsFor({ columnX: [NaN, Infinity], extents: layout.extents })).toEqual(def);
    expect(cameraBoundsFor({ columnX: undefined, extents: layout.extents } as never)).toEqual(def);
  });

  it("derives the column gap from the sanitized list only", () => {
    // NaN entries must not change the gap: same as the list without them.
    expect(cameraBoundsFor({ columnX: [-10, NaN, 10], extents: layout.extents })).toEqual(cameraBoundsFor({ columnX: [-10, 10], extents: layout.extents }));
  });
});

// Project the eight corners of the scene box (columns +- half a gap, floor to
// column height, lane depth) with a real look-at + perspective camera at home.
function ndcExtent(aspect: number): { x: number; y: number } {
  const l = { ...layout, aspect };
  const h = homePose(l);
  const f = { x: h.target.x - h.position.x, y: h.target.y - h.position.y, z: h.target.z - h.position.z };
  const fl = Math.hypot(f.x, f.y, f.z);
  const fwd = { x: f.x / fl, y: f.y / fl, z: f.z / fl };
  const rl = Math.hypot(fwd.z, fwd.x);
  const right = { x: -fwd.z / rl, y: 0, z: fwd.x / rl };
  const up = { x: right.y * fwd.z - right.z * fwd.y, y: right.z * fwd.x - right.x * fwd.z, z: right.x * fwd.y - right.y * fwd.x };
  const t = Math.tan((CAMERA_FOV_DEG * Math.PI) / 360);
  let mx = 0;
  let my = 0;
  for (const x of [-30, 30]) {
    for (const y of [0, 10]) {
      for (const z of [-8, 8]) {
        const d = { x: x - h.position.x, y: y - h.position.y, z: z - h.position.z };
        const depth = d.x * fwd.x + d.y * fwd.y + d.z * fwd.z;
        const sx = (d.x * right.x + d.y * right.y + d.z * right.z) / depth / (t * aspect);
        const sy = (d.x * up.x + d.y * up.y + d.z * up.z) / depth / t;
        mx = Math.max(mx, Math.abs(sx));
        my = Math.max(my, Math.abs(sy));
      }
    }
  }
  return { x: mx, y: my };
}

describe("home pose framing", () => {
  it("looks at the scene from about 36 degrees of azimuth and 36 of elevation", () => {
    const h = homePose(layout);
    const dx = h.position.x - h.target.x;
    const dy = h.position.y - h.target.y;
    const dz = h.position.z - h.target.z;
    const az = (Math.atan2(dx, dz) * 180) / Math.PI;
    const el = (Math.atan2(dy, Math.hypot(dx, dz)) * 180) / Math.PI;
    expect(az).toBeLessThan(-34);
    expect(az).toBeGreaterThan(-45);
    expect(el).toBeGreaterThan(34);
    expect(el).toBeLessThan(40);
  });

  it("fits the whole scene and fills the stage for portrait, square and landscape stages", () => {
    for (const aspect of [0.6, 1, 1.5, 2, 2.5]) {
      const e = ndcExtent(aspect);
      expect(Math.max(e.x, e.y)).toBeLessThanOrEqual(1);
      expect(Math.max(e.x, e.y)).toBeGreaterThan(0.8); // not a tiny scene in a big stage
    }
  });

  it("keeps the camera inside its own distance limits at every aspect", () => {
    for (const aspect of [0.5, 2.5]) {
      const b = cameraBoundsFor({ ...layout, aspect });
      const d = dist(b.home, b.target);
      expect(d).toBeGreaterThanOrEqual(b.minDistance);
      expect(d).toBeLessThanOrEqual(b.maxDistance);
    }
  });

  it("ignores a non-finite or non-positive aspect", () => {
    expect(cameraBoundsFor({ ...layout, aspect: NaN })).toEqual(cameraBoundsFor(layout));
    expect(cameraBoundsFor({ ...layout, aspect: -1 })).toEqual(cameraBoundsFor(layout));
  });
});

describe("quantizeAspect", () => {
  it("rounds to half steps inside [0.5, 2.5] so a resize does not reset the camera constantly", () => {
    expect(quantizeAspect(790, 440)).toBe(2);
    expect(quantizeAspect(800, 800)).toBe(1);
    expect(quantizeAspect(300, 900)).toBe(0.5);
    expect(quantizeAspect(3000, 100)).toBe(2.5);
    expect(quantizeAspect(0, 100)).toBe(2);
    expect(quantizeAspect(NaN, 100)).toBe(2);
  });
});

describe("reframe", () => {
  const small = cameraBoundsFor({ columnX: [-25, -15, -5, 5, 15, 25], extents: { width: 60, depth: 16, height: 10 } });
  const big = cameraBoundsFor({ columnX: [-25, -15, -5, 5, 15, 25], extents: { width: 60, depth: 60, height: 10 } });
  const pose = { position: { x: 5, y: 8, z: 20 }, target: { x: 1, y: 1, z: 0 } };

  it("an untouched camera (or no previous pose) goes to the new home", () => {
    expect(reframe(pose, false, big)).toEqual({ position: big.home, target: big.target });
    expect(reframe(null, true, big)).toEqual({ position: big.home, target: big.target });
  });
  it("a moved camera keeps its pose when it fits", () => {
    expect(reframe(pose, true, big)).toEqual(pose);
  });
  it("a moved camera is clamped to the new bounds", () => {
    const far = { position: { x: 0, y: 5000, z: 0 }, target: { x: 900, y: 900, z: 900 } };
    const r = reframe(far, true, small);
    expect(r.target.x).toBeLessThanOrEqual(small.panMax.x);
    expect(r.target.z).toBeLessThanOrEqual(small.panMax.z);
    expect(Math.hypot(r.position.x - r.target.x, r.position.y - r.target.y, r.position.z - r.target.z)).toBeLessThanOrEqual(small.maxDistance + 1e-6);
  });
  it("non-finite input goes home", () => {
    expect(reframe({ position: { x: NaN, y: 1, z: 1 }, target: pose.target }, true, big).position).toEqual(big.home);
  });
});
