// Wire types for the W1 read-only server. Money and quantities arrive as
// decimal strings and must stay strings (see format.ts).

export type Mode = "live" | "demo" | "synthetic";
export type FrameType = "snapshot" | "delta";

export type Kind =
  | "portfolio"
  | "position"
  | "fill"
  | "decision"
  | "asset_tick"
  | "pipeline_event"
  | "health";

export interface Message {
  // Wider than Kind on purpose: unknown kinds are ignored by the reducer, not rejected.
  kind: Kind | (string & {});
  // ISO UTC. The age of a datum is always this timestamp, never dates inside data.
  ts: string;
  source: string;
  mode: Mode;
  data: Record<string, unknown>;
}

export interface Frame {
  type: FrameType;
  mode: Mode;
  messages: Message[];
}

const MODES: readonly string[] = ["live", "demo", "synthetic"];

function isRecord(x: unknown): x is Record<string, unknown> {
  return typeof x === "object" && x !== null && !Array.isArray(x);
}

export function isFrame(x: unknown): x is Frame {
  if (!isRecord(x)) return false;
  if (x.type !== "snapshot" && x.type !== "delta") return false;
  if (typeof x.mode !== "string" || !MODES.includes(x.mode)) return false;
  // Individual malformed messages are not checked here: the reducer drops and counts them one by one,
  // so one bad message never costs the whole frame (a snapshot included).
  return Array.isArray(x.messages);
}
