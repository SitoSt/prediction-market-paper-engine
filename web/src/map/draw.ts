// Thin canvas renderer for the asset map. `draw` allocates nothing: gradients,
// colours and label strings are prepared once by `buildTheme` / by the caller
// (outside the animation loop) and `draw` only issues context calls.
// Palette = tokens.css (Abismo, Niebla, Bruma, state colours). State is never
// conveyed by colour alone: position = filled core + halo, rejection = dashed
// ring, stale = hollow node, selected = solid outer ring.

import type { Island } from "./layout";
import type { SceneItem } from "./scene";

export interface Theme {
  background: string;
  fresh: string; // Niebla
  muted: string; // Bruma
  position: string;
  rejection: string;
  halos: (CanvasGradient | string)[]; // one per island, same order
  font: string;
}

export interface DrawScene {
  width: number;
  height: number;
  dpr: number;
  islands: readonly Island[];
  items: readonly SceneItem[];
  selectedKey: string | null;
  hoverKey: string | null;
  moreText: string | null; // "y N más", precomputed
  theme: Theme;
}

const DASH: number[] = [3, 3];
const NO_DASH: number[] = [];
const TAU = Math.PI * 2;

export const PALETTE = {
  abismo: "#0f151b",
  niebla: "#c9d4dc",
  bruma: "#7e93a3",
  position: "#0E9F88",
  rejection: "#F0566E",
} as const;

// Called when the layout (or the pixel size) changes, never per frame.
export function buildTheme(ctx: CanvasRenderingContext2D, islands: readonly Island[]): Theme {
  const halos = islands.map((isl) => {
    const g = ctx.createRadialGradient(isl.cx, isl.cy, 0, isl.cx, isl.cy, isl.radius);
    g.addColorStop(0, "rgba(126,147,163,0.16)");
    g.addColorStop(0.7, "rgba(126,147,163,0.06)");
    g.addColorStop(1, "rgba(126,147,163,0)");
    return g;
  });
  return {
    background: PALETTE.abismo,
    fresh: PALETTE.niebla,
    muted: PALETTE.bruma,
    position: PALETTE.position,
    rejection: PALETTE.rejection,
    halos,
    font: '11px "IBM Plex Sans", system-ui, sans-serif',
  };
}

export function draw(ctx: CanvasRenderingContext2D, s: DrawScene): void {
  const t = s.theme;
  ctx.setTransform(s.dpr, 0, 0, s.dpr, 0, 0);
  ctx.globalAlpha = 1;
  ctx.setLineDash(NO_DASH);
  ctx.fillStyle = t.background;
  ctx.fillRect(0, 0, s.width, s.height);

  ctx.font = t.font;
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  for (let i = 0; i < s.islands.length; i++) {
    const isl = s.islands[i];
    ctx.fillStyle = t.halos[i];
    ctx.beginPath();
    ctx.arc(isl.cx, isl.cy, isl.radius, 0, TAU);
    ctx.fill();
    ctx.globalAlpha = 0.28; // thin outline of the island, no glow
    ctx.strokeStyle = t.muted;
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.globalAlpha = 1;
    ctx.fillStyle = t.muted;
    ctx.fillText(isl.network, isl.cx, isl.cy + isl.radius + 6);
  }

  for (let i = 0; i < s.items.length; i++) {
    const it = s.items[i];
    if (it.r <= 0) continue;
    ctx.globalAlpha = it.alpha;
    if (it.position) {
      ctx.fillStyle = t.position;
      ctx.globalAlpha = it.alpha * 0.28;
      ctx.beginPath();
      ctx.arc(it.x, it.y, it.r + 5, 0, TAU);
      ctx.fill();
      ctx.globalAlpha = it.alpha;
    }
    ctx.beginPath();
    ctx.arc(it.x, it.y, it.r, 0, TAU);
    if (it.stale) {
      ctx.strokeStyle = t.muted;
      ctx.lineWidth = 1.25;
      ctx.stroke();
    } else {
      ctx.fillStyle = it.alpha > 0.7 ? t.fresh : t.muted;
      ctx.fill();
    }
    if (it.position) {
      ctx.fillStyle = t.position;
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(it.x, it.y, Math.max(1.5, it.r * 0.55), 0, TAU);
      ctx.fill();
    }
    if (it.rejection !== null) {
      ctx.globalAlpha = 1;
      ctx.strokeStyle = t.rejection;
      ctx.lineWidth = 1.5;
      ctx.setLineDash(DASH);
      ctx.beginPath();
      ctx.arc(it.x, it.y, it.r + 5, 0, TAU);
      ctx.stroke();
      ctx.setLineDash(NO_DASH);
    }
    if (it.flash > 0) {
      ctx.globalAlpha = it.flash * 0.85;
      ctx.strokeStyle = it.rejection !== null ? t.rejection : t.fresh;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(it.x, it.y, it.r + 2 + (1 - it.flash) * 12, 0, TAU);
      ctx.stroke();
    }
    if (it.key === s.hoverKey && it.key !== s.selectedKey) {
      ctx.globalAlpha = 0.9;
      ctx.strokeStyle = t.muted;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(it.x, it.y, it.r + 4, 0, TAU);
      ctx.stroke();
    }
    if (it.key === s.selectedKey) {
      ctx.globalAlpha = 1;
      ctx.strokeStyle = t.fresh;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(it.x, it.y, it.r + 8, 0, TAU);
      ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;
  if (s.moreText !== null) {
    ctx.fillStyle = t.muted;
    ctx.textAlign = "right";
    ctx.textBaseline = "bottom";
    ctx.fillText(s.moreText, s.width - 10, s.height - 8);
  }
}
