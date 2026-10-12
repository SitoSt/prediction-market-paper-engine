// DOM labels for rejection bursts (outside the Canvas, over the scene). At most
// MAX_LABELS are visible; each shows the reason_code VERBATIM ("sin motivo"
// when there is none) and fades out in ~2 s. They are aria-hidden: the same
// information is in the Decisions table, and a live region would spam.
// Everything is imperative (refs, style writes, timers): no React state per
// frame. The controller is created by the owner of the scene and handed both
// to <Pulses> (which pushes codes and projects the anchor) and to <RejectLabels>
// (which renders the slots).
// CONTAINER CONTRACT: <RejectLabels> must be mounted in the SAME positioned
// container as the Canvas (its anchor is in canvas CSS pixels, origin top-left).
// Scene3D has no overlay slot, so the parent places it as a sibling of the
// canvas inside a position:relative box of the same size.

import { useEffect, useRef } from "react";
import { displayName } from "../format";

export const MAX_LABELS = 3;
export const LABEL_LIFETIME_MS = 2000;
// Labels hang below the Risk column top (where the stage label sits above it)
// by a fixed screen offset and stack downward.
export const ANCHOR_OFFSET_PX = 14;
export const NO_REASON_LABEL = "sin motivo"; // same text as derive.NO_REASON, kept local to avoid a dependency

export class RejectLabelController {
  reducedMotion = false;
  private slots: (HTMLElement | null)[] = [];
  private readonly timers: (ReturnType<typeof setTimeout> | null)[] = Array.from({ length: MAX_LABELS }, () => null);
  private readonly born = new Float64Array(MAX_LABELS); // 0 = free
  private readonly order = new Float64Array(MAX_LABELS);
  private counter = 0;
  private visible = 0;
  private anchorX = 0;
  private anchorY = 0;
  private shown = true;

  get visibleCount(): number {
    return this.visible;
  }

  bind(slots: (HTMLElement | null)[]): void {
    this.slots = slots;
  }

  // Shows `code` in a free slot, or replaces the oldest visible one.
  push(code: string | null): void {
    let slot = -1;
    let oldest = Infinity;
    for (let i = 0; i < MAX_LABELS; i++) {
      if (!this.slots[i]) continue;
      if (this.born[i] === 0) {
        slot = i;
        break;
      }
      if (this.order[i] < oldest) {
        oldest = this.order[i];
        slot = i;
      }
    }
    if (slot < 0) return;
    const el = this.slots[slot]!;
    const wasFree = this.born[slot] === 0;
    this.clearTimer(slot);
    if (wasFree) this.visible++;
    this.born[slot] = 1;
    this.order[slot] = ++this.counter;
    el.textContent = code === null || code === "" ? NO_REASON_LABEL : displayName(code); // bidi controls stripped
    el.style.visibility = this.shown ? "" : "hidden";
    el.style.transition = "none";
    el.style.opacity = "1";
    this.place(slot);
    if (!this.reducedMotion) {
      void el.offsetWidth; // commit opacity 1 before the transition starts
      el.style.transition = `opacity ${LABEL_LIFETIME_MS}ms linear`;
      el.style.opacity = "0";
    }
    this.timers[slot] = setTimeout(() => this.expire(slot), LABEL_LIFETIME_MS);
  }

  // Moves the visible labels to the projected screen point (CSS px).
  // `inFront` false (behind the camera) hides them. Unchanged rounded
  // coordinates do not rewrite style.transform.
  anchor(x: number, y: number, inFront = true): void {
    if (inFront !== this.shown) {
      this.shown = inFront;
      for (let i = 0; i < MAX_LABELS; i++) {
        const el = this.slots[i];
        if (el) el.style.visibility = inFront ? "" : "hidden";
      }
    }
    const rx = Math.round(x);
    const ry = Math.round(y);
    if (rx === this.anchorX && ry === this.anchorY) return;
    this.anchorX = rx;
    this.anchorY = ry;
    for (let i = 0; i < MAX_LABELS; i++) if (this.born[i] !== 0) this.place(i);
  }

  // Drops every visible label at once (no fade) and clears timers; the next
  // push starts from a clean slate. Used when the frame loop resumes after a gap.
  clear(): void {
    for (let i = 0; i < MAX_LABELS; i++) {
      this.clearTimer(i);
      if (this.born[i] !== 0) {
        this.born[i] = 0;
        const el = this.slots[i];
        if (el) {
          el.style.transition = "none";
          el.style.opacity = "0";
          el.textContent = "";
        }
      }
    }
    this.visible = 0;
  }

  dispose(): void {
    for (let i = 0; i < MAX_LABELS; i++) {
      this.clearTimer(i);
      this.born[i] = 0;
    }
    this.visible = 0;
  }

  private place(i: number): void {
    const el = this.slots[i];
    if (el) el.style.transform = `translate(${this.anchorX}px, ${this.anchorY}px) translate(-50%, calc(${ANCHOR_OFFSET_PX}px + ${i * 1.7}em))`;
  }

  private clearTimer(i: number): void {
    const t = this.timers[i];
    if (t !== null) clearTimeout(t);
    this.timers[i] = null;
  }

  private expire(i: number): void {
    this.timers[i] = null;
    if (this.born[i] === 0) return;
    this.born[i] = 0;
    this.visible--;
    const el = this.slots[i];
    if (el) {
      el.style.transition = "none";
      el.style.opacity = "0";
      el.textContent = "";
    }
  }
}

export function RejectLabels({ controller }: { controller: RejectLabelController }) {
  const refs = useRef<(HTMLLIElement | null)[]>([]);
  useEffect(() => {
    controller.bind(refs.current);
    return () => {
      controller.dispose();
      controller.bind([]);
    };
  }, [controller]);
  return (
    <ul className="scene3d-labels scene3d-reject-labels" aria-hidden="true">
      {Array.from({ length: MAX_LABELS }, (_, i) => (
        <li
          key={i}
          ref={(el) => {
            refs.current[i] = el;
          }}
          style={{ opacity: 0 }}
        />
      ))}
    </ul>
  );
}

// Presentational HUD text: how many pulses were grouped by the rate limit.
export function PulseStats({ merged, possiblyLost }: { merged: number; possiblyLost: number }) {
  if (!(merged > 0) && !(possiblyLost > 0)) return null;
  return (
    <p className="pulse-stats">
      {merged > 0 ? <span>pulsos agrupados: {merged}</span> : null}
      {possiblyLost > 0 ? <span>pulsos no animados: {possiblyLost}</span> : null}
    </p>
  );
}
