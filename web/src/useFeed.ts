// WebSocket feed hook. Receive-only: WebSocketLike has no `send`, so the type
// system itself rules out writing to the server. Reconnects with a doubling
// wait (1 s .. 30 s) that resets after a good frame. No polling timers.

import { useEffect, useReducer, useRef } from "react";
import { wsUrl } from "./endpoint";
import { applyFrame, initialState, noteDropped, setConnected, type FeedState } from "./store";
import { isFrame, type Frame } from "./wire";

export const BACKOFF_START_MS = 1000;
export const BACKOFF_MAX_MS = 30000;

export interface WebSocketLike {
  onopen: ((ev?: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
  onclose: ((ev?: unknown) => void) | null;
  onerror: ((ev?: unknown) => void) | null;
  close(): void;
}

export interface UseFeedOptions {
  createSocket?: (url: string) => WebSocketLike;
  now?: () => number;
  location?: Pick<Location, "protocol" | "host">;
}

export interface Feed {
  state: FeedState;
  disconnectedSince: number | null;
}

type Action =
  | { type: "open" }
  | { type: "close"; at: number }
  | { type: "frame"; frame: Frame; at: number }
  | { type: "dropped" };

interface Model extends Feed {}

function reducer(model: Model, action: Action): Model {
  switch (action.type) {
    case "open":
      return { state: setConnected(model.state, true), disconnectedSince: null };
    case "close":
      return {
        state: setConnected(model.state, false),
        // Keep the earliest moment of this outage.
        disconnectedSince: model.disconnectedSince ?? action.at,
      };
    case "frame":
      return { ...model, state: applyFrame(model.state, action.frame, action.at) };
    case "dropped":
      return { ...model, state: noteDropped(model.state) };
  }
}

function init(): Model {
  return { state: initialState(), disconnectedSince: null };
}

export function useFeed(options: UseFeedOptions = {}): Feed {
  const [model, dispatch] = useReducer(reducer, undefined, init);
  const optionsRef = useRef(options);
  optionsRef.current = options;

  useEffect(() => {
    let disposed = false;
    let socket: WebSocketLike | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let wait = BACKOFF_START_MS;

    const now = () => (optionsRef.current.now ?? Date.now)();

    const connect = () => {
      timer = null;
      const opts = optionsRef.current;
      const url = wsUrl(opts.location ?? window.location);
      let ws: WebSocketLike;
      try {
        ws = opts.createSocket ? opts.createSocket(url) : (new WebSocket(url) as WebSocketLike);
      } catch {
        // A throwing constructor (bad URL, blocked) behaves like a close:
        // never stop reconnecting.
        socket = null;
        dispatch({ type: "close", at: now() });
        timer = setTimeout(connect, wait);
        wait = Math.min(wait * 2, BACKOFF_MAX_MS);
        return;
      }
      socket = ws;
      ws.onopen = () => {
        if (disposed || socket !== ws) return;
        dispatch({ type: "open" });
      };
      ws.onmessage = (ev) => {
        if (disposed || socket !== ws) return;
        let parsed: unknown;
        try {
          parsed = typeof ev.data === "string" ? JSON.parse(ev.data) : undefined;
        } catch {
          parsed = undefined;
        }
        if (!isFrame(parsed)) {
          dispatch({ type: "dropped" });
          return;
        }
        wait = BACKOFF_START_MS;
        dispatch({ type: "frame", frame: parsed, at: now() });
      };
      ws.onerror = () => {
        // onclose always follows; reconnect is scheduled there.
      };
      ws.onclose = () => {
        if (disposed || socket !== ws) return;
        socket = null;
        dispatch({ type: "close", at: now() });
        timer = setTimeout(connect, wait);
        wait = Math.min(wait * 2, BACKOFF_MAX_MS);
      };
    };

    connect();
    return () => {
      disposed = true;
      if (timer !== null) clearTimeout(timer);
      timer = null;
      const s = socket;
      socket = null;
      if (s) {
        s.onopen = s.onmessage = s.onclose = s.onerror = null;
        s.close();
      }
    };
  }, []);

  return model;
}
