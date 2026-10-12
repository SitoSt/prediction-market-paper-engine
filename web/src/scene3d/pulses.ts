// Fixed-size pulse pool and the feeder that turns the pipeline-event ring into
// pulses. Pure: no React, no three, no clock (`now` is injected). The pool
// allocates its typed arrays once; spawn/step/writePositions never allocate,
// so the future Points buffer can be filled every frame without GC pressure.

import { MAX_DELTA } from "./placement3d";
import { STAGES } from "./stages";
import { MAX_PIPELINE_EVENTS, type PipelineEvent } from "../store";

export const POOL_SIZE = 256;
export const MAX_PULSES_PER_SECOND = 30;

export const KIND_FLOW = 0;
export const KIND_REJECT = 1;
export type PulseKind = "flow" | "reject";

// Segments (or burst expansions) per second.
export const FLOW_SPEED = 1.1;
export const REJECT_SPEED = 1.6;

export const RISK_INDEX = STAGES.indexOf("risk");
export const LEDGER_INDEX = STAGES.length - 1;

export interface SpawnOptions {
  stageIndex: number; // index into STAGES where the pulse starts
  intensity: number; // 0..1
  kind: PulseKind;
}

export class PulsePool {
  // progress: 0..1 along the segment stageFrom -> stageFrom+1. For a pulse on
  // the last stage (ledger) there is no next segment: progress still runs but
  // the position stays (it fades in place). For a reject pulse progress is the
  // burst expansion at the risk column, not travel.
  readonly stageFrom = new Uint8Array(POOL_SIZE);
  readonly progress = new Float32Array(POOL_SIZE);
  readonly speed = new Float32Array(POOL_SIZE);
  readonly intensity = new Float32Array(POOL_SIZE);
  readonly kind = new Uint8Array(POOL_SIZE);
  readonly active = new Uint8Array(POOL_SIZE);
  readonly age = new Float32Array(POOL_SIZE);

  private count = 0;

  get activeCount(): number {
    return this.count;
  }

  // Takes a free slot; when the pool is full it REPLACES the oldest active
  // pulse (largest age), so capacity is never exceeded. Returns the slot. A
  // reject pulse always bursts at the risk stage, whatever stageIndex says.
  spawn(opts: SpawnOptions): number {
    const reject = opts.kind === "reject";
    let slot = -1;
    let oldest = -1;
    let oldestAge = -1;
    for (let i = 0; i < POOL_SIZE; i++) {
      if (this.active[i] === 0) {
        slot = i;
        break;
      }
      if (this.age[i] > oldestAge) {
        oldestAge = this.age[i];
        oldest = i;
      }
    }
    if (slot < 0) slot = oldest; // full: replace the oldest (count unchanged)
    else this.count++;
    const from = reject ? RISK_INDEX : Math.min(Math.max(Math.trunc(opts.stageIndex) || 0, 0), LEDGER_INDEX);
    this.stageFrom[slot] = from;
    this.progress[slot] = 0;
    this.speed[slot] = reject ? REJECT_SPEED : FLOW_SPEED;
    this.intensity[slot] = Math.min(Math.max(opts.intensity, 0), 1) || 0;
    this.kind[slot] = reject ? KIND_REJECT : KIND_FLOW;
    this.active[slot] = 1;
    this.age[slot] = 0;
    return slot;
  }

  // Advances every active pulse by delta seconds (clamped to [0, MAX_DELTA]
  // so a tab coming back from hidden does not jump) and frees finished ones.
  // Returns the number of active pulses.
  step(delta: number): number {
    const dt = Math.min(delta > 0 ? delta : 0, MAX_DELTA);
    for (let i = 0; i < POOL_SIZE; i++) {
      if (this.active[i] === 0) continue;
      this.age[i] += dt;
      this.progress[i] += this.speed[i] * dt;
      if (this.progress[i] >= 1) {
        this.active[i] = 0;
        this.count--;
      }
    }
    return this.count;
  }

  // Test-only: the backing arrays, to assert they are never reallocated.
  __buffers(): readonly (Float32Array | Uint8Array)[] {
    return [this.stageFrom, this.progress, this.speed, this.intensity, this.kind, this.active, this.age];
  }

  // Fills intensity/kind/progress in the SAME compact order as writePositions
  // (active slots by ascending index) and returns how many were written. Call
  // both in the same frame, with no spawn/step in between. For a reject burst
  // writePositions gives the risk column and progress is the burst expansion.
  writeAttributes(out: { intensity: Float32Array; kind: Float32Array | Uint8Array; progress: Float32Array }): number {
    const room = Math.min(out.intensity.length, out.kind.length, out.progress.length);
    let n = 0;
    for (let i = 0; i < POOL_SIZE && n < room; i++) {
      if (this.active[i] === 0) continue;
      out.intensity[n] = this.intensity[i];
      out.kind[n] = this.kind[i];
      out.progress[n] = this.progress[i];
      n++;
    }
    return n;
  }

  reset(): void {
    this.active.fill(0);
    this.progress.fill(0);
    this.age.fill(0);
    this.intensity.fill(0);
    this.count = 0;
  }

  // Writes x,y,z triples of the active pulses into `out` (caller-provided,
  // reused every frame) and returns how many pulses were written. x is
  // interpolated between the stage columns; y and z are 0 (lane centre).
  // Reject bursts and ledger pulses stay at their column.
  writePositions(out: Float32Array, columnX: readonly number[]): number {
    const room = Math.floor(out.length / 3); // same bound logic as writeAttributes callers must size consistently
    let n = 0;
    for (let i = 0; i < POOL_SIZE && n < room; i++) {
      if (this.active[i] === 0) continue;
      const s = this.stageFrom[i];
      const x0 = columnX[s] ?? 0;
      const travels = this.kind[i] === KIND_FLOW && s < LEDGER_INDEX;
      const x1 = travels ? (columnX[s + 1] ?? x0) : x0;
      const p = this.progress[i];
      out[n * 3] = x0 + (x1 - x0) * (p < 1 ? p : 1);
      out[n * 3 + 1] = 0;
      out[n * 3 + 2] = 0;
      n++;
    }
    return n;
  }
}

export interface FeedSource {
  pipelineEvents: readonly PipelineEvent[];
  epoch: number;
}

export interface FeederOptions {
  maxPerSecond?: number;
}

const WINDOW_MS = 1000;
const WINDOW_CAPACITY = 64;

// Fixed-capacity queue of timestamps (head pointer over a preallocated
// Float64Array): no allocation when pushing or pruning.
class TimeRing {
  readonly buf = new Float64Array(WINDOW_CAPACITY);
  private head = 0;
  private len = 0;
  get length(): number {
    return this.len;
  }
  get full(): boolean {
    return this.len >= WINDOW_CAPACITY;
  }
  push(t: number): void {
    if (this.len >= WINDOW_CAPACITY) return;
    this.buf[(this.head + this.len) % WINDOW_CAPACITY] = t;
    this.len++;
  }
  prune(now: number): void {
    while (this.len > 0 && now - this.buf[this.head] >= WINDOW_MS) {
      this.head = (this.head + 1) % WINDOW_CAPACITY;
      this.len--;
    }
  }
  clear(): void {
    this.head = 0;
    this.len = 0;
  }
}

export class PulseFeeder {
  private readonly max: number;
  private lastEpoch: number | null = null;
  private lastNow = -Infinity;
  private cursor = -1;
  private readonly spawned = new TimeRing(); // spawn times inside the window
  private readonly mergedTimes = new TimeRing(); // merge times inside the window
  private readonly pending: number[] = STAGES.map(() => 0); // merged, not yet shown, per stage
  private readonly pendingReject: boolean[] = STAGES.map(() => false);
  private mergedTotal = 0;
  private lostCount = 0;
  resets = 0;

  constructor(options: FeederOptions = {}) {
    this.max = Math.min(options.maxPerSecond ?? MAX_PULSES_PER_SECOND, WINDOW_CAPACITY);
  }

  // Events absorbed by the rate limit since this feeder was created.
  get merged(): number {
    return this.mergedTotal;
  }

  // Events absorbed in the 1 s window ending at the last feed.
  get mergedLastSecond(): number {
    return this.mergedTimes.length;
  }

  // Monotonic count of feed calls where events were possibly lost (the ring
  // overflowed between frames): the ring was full and every entry was newer
  // than the cursor. It cannot be proven from seq alone (other messages also
  // advance seq), hence "possibly".
  get possiblyLost(): number {
    return this.lostCount;
  }

  // Test-only: the preallocated window buffers, to assert they are reused.
  __buffers(): readonly Float64Array[] {
    return [this.spawned.buf, this.mergedTimes.buf];
  }

  private static newest(events: readonly PipelineEvent[]): number {
    let m = -1;
    for (const e of events) if (e.seq > m) m = e.seq;
    return m;
  }

  // Fast-forwards to the newest event WITHOUT spawning and without counting
  // anything as merged or possibly lost: used when the frame loop resumes
  // after a gap (hidden tab, pause), so the backlog is history, not a burst.
  // Pending merged-but-unshown pulses are dropped too.
  resync(state: FeedSource, now: number): void {
    this.lastEpoch = state.epoch;
    this.lastNow = now;
    this.cursor = PulseFeeder.newest(state.pipelineEvents ?? []);
    this.spawned.clear();
    this.mergedTimes.clear();
    this.pending.fill(0);
    this.pendingReject.fill(false);
  }

  // Spawns one pulse per ring event newer than the cursor, at most `max` per
  // sliding second. Excess events are not spawned: they are counted in
  // `merged` and accumulated per stage; when the window has room again one
  // aggregated pulse per stage is spawned with
  // intensity = min(1, 0.4 + 0.1 * mergedForThatStage) (kind reject if any
  // merged event of that stage was a reject). The first call only moves the
  // cursor to the newest seq (a fresh scene never replays history). An epoch
  // change (snapshot) restarts the cursor at 0 (seqs restart) and then feeds
  // the ring normally. A seq going backwards without an epoch change also
  // restarts the cursor at 0; `now` going backwards clears the windows.
  feed(state: FeedSource, now: number, pool: PulsePool, isReject?: (event: PipelineEvent) => boolean): void {
    const events = state.pipelineEvents ?? [];
    if (this.lastEpoch === null) {
      this.lastEpoch = state.epoch;
      this.lastNow = now;
      this.cursor = PulseFeeder.newest(events);
      return;
    }
    if (now < this.lastNow) {
      this.spawned.clear();
      this.mergedTimes.clear();
    }
    this.lastNow = now;
    let checkLost = true;
    if (state.epoch !== this.lastEpoch) {
      this.lastEpoch = state.epoch;
      this.cursor = 0;
      this.resets++;
      this.pending.fill(0);
      this.pendingReject.fill(false);
      checkLost = false;
    } else if (PulseFeeder.newest(events) < this.cursor) {
      this.cursor = 0;
      checkLost = false;
    }
    this.spawned.prune(now);
    this.mergedTimes.prune(now);
    if (checkLost && events.length >= MAX_PIPELINE_EVENTS) {
      let allNew = true;
      for (const e of events) {
        if (e.seq <= this.cursor) {
          allNew = false;
          break;
        }
      }
      if (allNew) this.lostCount++;
    }
    let newest = this.cursor;
    for (const ev of events) {
      if (ev.seq <= this.cursor) continue;
      if (ev.seq > newest) newest = ev.seq;
      const stageIndex = STAGES.indexOf(ev.stage as (typeof STAGES)[number]);
      if (stageIndex < 0) continue;
      const reject = isReject?.(ev) === true;
      if (this.spawned.length < this.max && !this.spawned.full) {
        this.spawned.push(now);
        pool.spawn({ stageIndex, intensity: 0.4, kind: reject ? "reject" : "flow" });
      } else {
        this.mergedTotal++;
        this.mergedTimes.push(now);
        this.pending[stageIndex]++;
        if (reject) this.pendingReject[stageIndex] = true;
      }
    }
    this.cursor = newest;
    for (let s = 0; s < this.pending.length && this.spawned.length < this.max && !this.spawned.full; s++) {
      if (this.pending[s] === 0) continue;
      this.spawned.push(now);
      pool.spawn({ stageIndex: s, intensity: Math.min(1, 0.4 + 0.1 * this.pending[s]), kind: this.pendingReject[s] ? "reject" : "flow" });
      this.pending[s] = 0;
      this.pendingReject[s] = false;
    }
  }
}
