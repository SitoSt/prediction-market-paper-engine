import { StrictMode } from "react";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import source from "./useFeed.ts?raw";
import { BACKOFF_MAX_MS, BACKOFF_START_MS, useFeed, type WebSocketLike } from "./useFeed";

class FakeSocket implements WebSocketLike {
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  sendCalls = 0;
  close() {
    this.closed = true;
  }
  // Test helper: any send attempt would be a bug, and the type has no send.
  open() { this.onopen?.(); }
  say(data: unknown) { this.onmessage?.({ data }); }
  drop() { this.onclose?.(); }
}

const goodFrame = JSON.stringify({
  type: "delta",
  mode: "demo",
  messages: [{ kind: "fill", ts: "2026-10-11T10:00:00Z", source: "t", mode: "demo", data: { run_id: "r", fill_id: "a" } }],
});

let sockets: FakeSocket[];
let urls: string[];
let clock: number;
const options = () => ({
  createSocket: (url: string) => {
    urls.push(url);
    const s = new FakeSocket();
    sockets.push(s);
    return s;
  },
  now: () => clock,
  location: { protocol: "http:", host: "h:1" },
});

beforeEach(() => {
  vi.useFakeTimers();
  sockets = [];
  urls = [];
  clock = 1000;
});
afterEach(() => vi.useRealTimers());

describe("useFeed", () => {
  it("connects to the ws url and marks connected on open", () => {
    const { result } = renderHook(() => useFeed(options()));
    expect(urls).toEqual(["ws://h:1/ws"]);
    expect(result.current.state.connected).toBe(false);
    act(() => sockets[0].open());
    expect(result.current.state.connected).toBe(true);
    expect(result.current.disconnectedSince).toBeNull();
  });

  it("feeds a valid frame through applyFrame", () => {
    const { result } = renderHook(() => useFeed(options()));
    act(() => sockets[0].open());
    clock = 2000;
    act(() => sockets[0].say(goodFrame));
    expect(result.current.state.fills.size).toBe(1);
    expect(result.current.state.lastFrameAt).toBe(2000);
  });

  it("counts invalid JSON and invalid frames as dropped without closing", () => {
    const { result } = renderHook(() => useFeed(options()));
    act(() => sockets[0].open());
    act(() => sockets[0].say("{not json"));
    act(() => sockets[0].say(JSON.stringify({ type: "nope" })));
    act(() => sockets[0].say(42));
    expect(result.current.state.dropped).toBe(3);
    expect(sockets[0].closed).toBe(false);
    expect(result.current.state.connected).toBe(true);
  });

  it("marks disconnected and records since when on close", () => {
    const { result } = renderHook(() => useFeed(options()));
    act(() => sockets[0].open());
    clock = 5000;
    act(() => sockets[0].drop());
    expect(result.current.state.connected).toBe(false);
    expect(result.current.disconnectedSince).toBe(5000);
  });

  it("reconnects with doubling waits capped at 30 s", () => {
    renderHook(() => useFeed(options()));
    const waits: number[] = [];
    for (let i = 0; i < 8; i++) {
      const before = sockets.length;
      act(() => sockets[sockets.length - 1].drop());
      // Not reconnected before the wait elapses.
      let waited = 0;
      while (sockets.length === before) {
        act(() => vi.advanceTimersByTime(1));
        waited += 1;
        if (waited > BACKOFF_MAX_MS + 10) throw new Error("never reconnected");
      }
      waits.push(waited);
    }
    expect(waits).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]);
    expect(BACKOFF_START_MS).toBe(1000);
  });

  it("resets the wait to 1 s after a good frame", () => {
    renderHook(() => useFeed(options()));
    act(() => sockets[0].drop());
    act(() => vi.advanceTimersByTime(1000));
    act(() => sockets[1].drop());
    act(() => vi.advanceTimersByTime(2000));
    expect(sockets).toHaveLength(3);
    act(() => sockets[2].open());
    act(() => sockets[2].say(goodFrame));
    act(() => sockets[2].drop());
    act(() => vi.advanceTimersByTime(999));
    expect(sockets).toHaveLength(3);
    act(() => vi.advanceTimersByTime(1));
    expect(sockets).toHaveLength(4);
  });

  it("clears connected-since on reconnect and replaces state from the new snapshot", () => {
    const { result } = renderHook(() => useFeed(options()));
    act(() => sockets[0].open());
    act(() => sockets[0].say(goodFrame));
    act(() => sockets[0].drop());
    act(() => vi.advanceTimersByTime(1000));
    act(() => sockets[1].open());
    expect(result.current.disconnectedSince).toBeNull();
    act(() => sockets[1].say(JSON.stringify({ type: "snapshot", mode: "demo", messages: [] })));
    expect(result.current.state.fills.size).toBe(0);
  });

  it("closes the socket and cancels the timer on unmount, with no late reconnect or state", () => {
    const { unmount } = renderHook(() => useFeed(options()));
    act(() => sockets[0].drop());
    unmount();
    act(() => vi.advanceTimersByTime(60000));
    expect(sockets).toHaveLength(1);

    const second = renderHook(() => useFeed(options()));
    const s = sockets[1];
    second.unmount();
    expect(s.closed).toBe(true);
    act(() => s.drop());
    act(() => vi.advanceTimersByTime(60000));
    expect(sockets).toHaveLength(2);
  });

  it("never sends anything", () => {
    renderHook(() => useFeed(options()));
    act(() => sockets[0].open());
    expect(sockets[0].sendCalls).toBe(0);
    expect("send" in sockets[0]).toBe(false);
    expect(source).not.toContain(".send(");
  });

  it("keeps retrying when createSocket throws, on the first connect and later", () => {
    let calls = 0;
    const opts = {
      ...options(),
      createSocket: (url: string) => {
        calls += 1;
        if (calls === 1 || calls === 3) throw new Error("bad url");
        return options().createSocket(url);
      },
    };
    const { result } = renderHook(() => useFeed(opts));
    expect(calls).toBe(1);
    expect(result.current.state.connected).toBe(false);
    expect(result.current.disconnectedSince).toBe(1000);
    act(() => vi.advanceTimersByTime(1000));
    expect(calls).toBe(2);
    act(() => sockets[0].open());
    act(() => sockets[0].drop());
    act(() => vi.advanceTimersByTime(2000)); // call 3 throws (wait doubled, no good frame yet)
    expect(calls).toBe(3);
    expect(result.current.state.connected).toBe(false);
    act(() => vi.advanceTimersByTime(4000));
    expect(calls).toBe(4);
    act(() => sockets[sockets.length - 1].open());
    expect(result.current.state.connected).toBe(true);
  });

  it("leaves exactly one live socket after a StrictMode double mount", () => {
    renderHook(() => useFeed(options()), { wrapper: StrictMode });
    const live = sockets.filter((s) => !s.closed);
    expect(live).toHaveLength(1);
    act(() => vi.advanceTimersByTime(60000));
    expect(sockets.filter((s) => !s.closed)).toHaveLength(1);
  });
});
