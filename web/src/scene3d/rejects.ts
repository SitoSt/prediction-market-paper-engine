// Turns the decisions Map into "new rejection" events for the 3D scene.
// The web pipeline_event messages carry no asset and no reject flag, so the
// bursts at the Risk column are driven by risk decisions with allowed === false.
// Pure (no React, no three, no clock). Keeps only a cursor: no growing memory.

import type { FeedState } from "../store";

export const MAX_REJECTS_PER_POLL = 10;

export interface RejectEvent {
  key: string;
  marketId: string | null;
  reasonCode: string | null; // verbatim; null when absent (the view says "sin motivo")
  ts: number;
  seq: number;
}

// `fills` is optional: meme trades with status "rejected" also count.
export type RejectSource = Pick<FeedState, "decisions" | "epoch"> & Partial<Pick<FeedState, "fills">>;

const NONE: readonly RejectEvent[] = Object.freeze([]);

export class RejectWatcher {
  private epoch: number | null = null;
  private cursor = -1;
  private skippedTotal = 0;

  // Rejections dropped by the per-poll cap since this watcher was created.
  get skipped(): number {
    return this.skippedTotal;
  }

  private static newest(state: RejectSource): number {
    let m = -1;
    for (const e of state.decisions.values()) if (e.seq > m) m = e.seq;
    if (state.fills) for (const e of state.fills.values()) if (e.seq > m) m = e.seq;
    return m;
  }

  // Fast-forwards to the newest entry without returning anything and without
  // counting it as skipped: used when the frame loop resumes after a gap
  // (hidden tab, pause), so the backlog is history, not a burst.
  resync(state: RejectSource): void {
    this.epoch = state.epoch;
    this.cursor = RejectWatcher.newest(state);
  }

  // New rejected decisions since the previous poll, oldest first, at most
  // MAX_REJECTS_PER_POLL (the newest ones; the rest count in `skipped`). The
  // first poll and every epoch change (snapshot) only set the baseline: the
  // decisions already there are history and are never replayed.
  poll(state: RejectSource): readonly RejectEvent[] {
    const decisions = state.decisions;
    if (this.epoch === null || state.epoch !== this.epoch) {
      this.resync(state);
      return NONE;
    }
    const newest = RejectWatcher.newest(state);
    if (newest < this.cursor) {
      this.cursor = newest; // seq went backwards without an epoch change
      return NONE;
    }
    if (newest === this.cursor) return NONE;
    let out: RejectEvent[] | null = null;
    for (const [key, e] of decisions) {
      if (e.seq <= this.cursor) continue;
      if (e.msg.data.allowed !== false) continue;
      const d = e.msg.data;
      (out ??= []).push({
        key,
        marketId: typeof d.market_id === "string" ? d.market_id : null,
        reasonCode: typeof d.reason_code === "string" && d.reason_code !== "" ? d.reason_code : null,
        ts: e.ts,
        seq: e.seq,
      });
    }
    if (state.fills) {
      for (const [key, e] of state.fills) {
        if (e.seq <= this.cursor) continue;
        const d = e.msg.data;
        if (d.status !== "rejected") continue;
        (out ??= []).push({
          key,
          marketId: typeof d.pool_address === "string" ? d.pool_address : typeof d.market_id === "string" ? d.market_id : null,
          reasonCode: typeof d.reason === "string" && d.reason !== "" ? d.reason : null,
          ts: e.ts,
          seq: e.seq,
        });
      }
    }
    this.cursor = newest;
    if (out === null) return NONE;
    out.sort((a, b) => a.seq - b.seq);
    if (out.length > MAX_REJECTS_PER_POLL) {
      this.skippedTotal += out.length - MAX_REJECTS_PER_POLL;
      out = out.slice(out.length - MAX_REJECTS_PER_POLL);
    }
    return out;
  }
}
