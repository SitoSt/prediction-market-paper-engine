import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { STALE_AFTER_MS } from "../derive";
import { fakeContext } from "../map/fakeContext";
import { layoutNodes } from "../map/layout";
import { applyFrame, assetKey, initialState, type FeedState } from "../store";
import { LiveMap, MAP_CAPTION } from "./LiveMap";

const layoutCalls = vi.hoisted(() => ({ n: 0 }));
vi.mock("../map/layout", async (orig) => {
  const actual = await orig<typeof import("../map/layout")>();
  return {
    ...actual,
    layoutNodes: (...args: Parameters<typeof actual.layoutNodes>) => {
      layoutCalls.n += 1;
      return actual.layoutNodes(...args);
    },
  };
});

const NOW = Date.parse("2026-10-12T10:00:00Z");
const iso = (agoMs: number) => new Date(NOW - agoMs).toISOString();
const asset = (pool: string, agoMs = 1000, liq = "1000", network = "solana", price = "0.5") => ({
  kind: "asset_tick", ts: iso(agoMs), source: "demo", mode: "demo",
  data: { network, pool_address: pool, name: `${pool} / SOL`, price_usd: price, liquidity_usd: liq, fdv_usd: "5", source: "x" },
});
const decision = (market: string, reason: string) => ({
  kind: "decision", ts: iso(2000), source: "demo", mode: "demo",
  data: { run_id: "r", intent_id: `i-${market}`, market_id: market, allowed: false, reason_code: reason },
});
const build = (msgs: unknown[], base: FeedState = initialState(), type = "delta") =>
  applyFrame(base, { type, mode: "demo", messages: msgs } as never, NOW);

// Fake rAF queue and canvas.
let queue: Map<number, FrameRequestCallback>;
let nextId: number;
let fake: ReturnType<typeof fakeContext>;
let cancelled: number[];
const flushFrame = () => {
  const cbs = [...queue.values()];
  queue.clear();
  act(() => cbs.forEach((cb) => cb(0)));
};
// Runs frames until the loop goes idle; the animation clock advances 250 ms per frame.
const settle = (max = 50) => {
  for (let i = 0; i < max && queue.size > 0; i++) {
    clockNow += 250;
    flushFrame();
  }
};
let clockNow = 1000;
const clock = () => clockNow;
const KEY_A = assetKey({ network: "solana", pool_address: "a" }) as string;

beforeEach(() => {
  queue = new Map();
  nextId = 1;
  cancelled = [];
  clockNow = 1000;
  fake = fakeContext();
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    const id = nextId++;
    queue.set(id, cb);
    return id;
  });
  vi.stubGlobal("cancelAnimationFrame", (id: number) => {
    cancelled.push(id);
    queue.delete(id);
  });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => fake.ctx as never);
  Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const props = { now: NOW, selectedKey: null, onSelect: () => {}, reducedMotion: false, clock };

function nodePos(state: FeedState, key: string) {
  const lay = layoutNodes(state.assets, { width: 800, height: 480 });
  const n = lay.nodes.find((x) => x.key === key)!;
  return { clientX: n.x, clientY: n.y };
}

describe("LiveMap", () => {
  it("labels the canvas with a summary and explains what the map is", () => {
    const st = build([asset("a", 5000), asset("b", 9000, "1000", "base")]);
    render(<LiveMap state={st} {...props} />);
    const canvas = screen.getByRole("img");
    expect(canvas.getAttribute("aria-label")).toBe("2 assets en 2 redes, último dato hace 5 s");
    expect(canvas.getAttribute("title")).toBe(MAP_CAPTION);
    expect(screen.getByText(/no muestra bloques ni transacciones/)).toBeTruthy();
  });

  it("says so when there are no assets", () => {
    render(<LiveMap state={build([])} {...props} />);
    expect(screen.getByRole("img").getAttribute("aria-label")).toBe("Sin assets vigilados");
  });

  it("links to the table and lists the 20 most liquid assets as buttons", () => {
    const msgs = Array.from({ length: 30 }, (_, i) => asset(`p${i}`, 1000, String(1000 + i * 100)));
    render(<LiveMap state={build(msgs)} {...props} />);
    expect(screen.getByRole("link", { name: "Ver como tabla" }).getAttribute("href")).toBe("#assets-table");
    const buttons = screen.getAllByRole("button");
    expect(buttons).toHaveLength(20);
    expect(buttons[0].textContent).toContain("p29 / SOL");
  });

  it("cleans and isolates untrusted names in the card and list, and suffixes duplicates", () => {
    const evil = { ...asset("a"), data: { ...asset("a").data, name: "\u202EtreM / SOL" } };
    const dupA = { ...asset("AAAA1111zzzzWXYZ"), data: { ...asset("AAAA1111zzzzWXYZ").data, name: "Dup" } };
    const dupB = { ...asset("BBBB2222yyyyQRST"), data: { ...asset("BBBB2222yyyyQRST").data, name: "Dup" } };
    const st = build([evil, dupA, dupB]);
    render(<LiveMap state={st} {...props} selectedKey={KEY_A} />);
    const card = document.querySelector(".map-card") as HTMLElement;
    expect(card.querySelector("bdi")?.textContent).toBe("treM / SOL");
    expect(document.body.innerHTML).not.toContain("\u202E");
    const labels = screen.getAllByRole("button").map((b) => b.textContent);
    expect(labels.some((t) => t?.includes("Dup · AAAA…WXYZ"))).toBe(true);
    expect(labels.some((t) => t?.includes("Dup · BBBB…QRST"))).toBe(true);
  });

  it("selects with the keyboard list and shows the card", () => {
    const onSelect = vi.fn();
    const st = build([asset("a", 4000, "2500.5", "solana", "0.123")]);
    const { rerender } = render(<LiveMap state={st} {...props} onSelect={onSelect} />);
    fireEvent.click(screen.getByRole("button", { name: /a \/ SOL, solana/ }));
    expect(onSelect).toHaveBeenCalledWith(KEY_A);
    rerender(<LiveMap state={st} {...props} onSelect={onSelect} selectedKey={KEY_A} />);
    const card = document.querySelector(".map-card") as HTMLElement;
    expect(card.textContent).toContain("a / SOL");
    expect(card.textContent).toContain("solana");
    expect(card.textContent).toContain("0,123");
    expect(card.textContent).toContain("2 500,5");
    expect(card.textContent).toContain("hace 4 s");
    // The card is an overlay inside the stage, not a block under the map.
    expect(card.parentElement!.classList.contains("live-map__stage")).toBe(true);
  });

  it("dismisses the card with the close button and with Escape", () => {
    const onDeselect = vi.fn();
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} onSelect={() => {}} onDeselect={onDeselect} selectedKey={KEY_A} />);
    fireEvent.click(screen.getByRole("button", { name: "Cerrar detalle" }));
    expect(onDeselect).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(screen.getByRole("img"), { key: "Escape" });
    expect(onDeselect).toHaveBeenCalledTimes(2);
  });

  it("moves focus to the map stage when the card closes (button or Escape)", () => {
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} onSelect={() => {}} onDeselect={() => {}} selectedKey={KEY_A} />);
    const stage = document.querySelector(".live-map__stage") as HTMLElement;
    expect(stage.getAttribute("tabindex")).toBe("-1");
    fireEvent.click(screen.getByRole("button", { name: "Cerrar detalle" }));
    expect(document.activeElement).toBe(stage);
    (document.activeElement as HTMLElement).blur();
    fireEvent.keyDown(screen.getAllByRole("button")[0], { key: "Escape" });
    expect(document.activeElement).toBe(stage);
  });

  it("Escape deselects when focus is in the map list", () => {
    const onDeselect = vi.fn();
    render(<LiveMap state={build([asset("a")])} {...props} onSelect={() => {}} onDeselect={onDeselect} selectedKey={KEY_A} />);
    const listButton = document.querySelector(".map-list button") as HTMLElement;
    listButton.focus();
    fireEvent.keyDown(listButton, { key: "Escape" });
    expect(onDeselect).toHaveBeenCalledTimes(1);
  });

  it("follows prefers-reduced-motion changes and cleans its listener", () => {
    let listener: (() => void) | null = null;
    let matches = false;
    const removed = vi.fn();
    vi.stubGlobal("matchMedia", () => ({
      get matches() { return matches; },
      addEventListener: (_: string, l: () => void) => { listener = l; },
      removeEventListener: (_: string, l: () => void) => { if (l === listener) { removed(); listener = null; } },
    }));
    const { unmount } = render(<LiveMap state={build([asset("a")])} {...props} reducedMotion={undefined} onSelect={() => {}} />);
    expect(listener).not.toBeNull();
    matches = true;
    act(() => listener!());
    settle();
    unmount();
    expect(removed).toHaveBeenCalledTimes(1);
  });

  it("does not call onDeselect on Escape when nothing is selected", () => {
    const onDeselect = vi.fn();
    render(<LiveMap state={build([asset("a")])} {...props} onSelect={() => {}} onDeselect={onDeselect} />);
    fireEvent.keyDown(screen.getByRole("img"), { key: "Escape" });
    expect(onDeselect).not.toHaveBeenCalled();
  });

  it("selects by clicking a node on the canvas (distance, not DOM)", () => {
    const onSelect = vi.fn();
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} onSelect={onSelect} />);
    const canvas = screen.getByRole("img");
    fireEvent.click(canvas, nodePos(st, KEY_A));
    expect(onSelect).toHaveBeenCalledWith(KEY_A);
    onSelect.mockClear();
    fireEvent.click(canvas, { clientX: 2, clientY: 2 });
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("shows a tooltip on hover (resolved on the next frame) and Escape clears it", () => {
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} />);
    settle();
    const canvas = screen.getByRole("img");
    fireEvent.pointerMove(canvas, nodePos(st, KEY_A));
    expect(document.querySelector(".map-tip")).toBeNull(); // not before the frame
    settle();
    expect(document.querySelector(".map-tip")?.textContent).toContain("a / SOL");
    fireEvent.keyDown(canvas, { key: "Escape" });
    expect(document.querySelector(".map-tip")).toBeNull();
  });

  it("shows the rejection reason verbatim in the tooltip", () => {
    const st = build([asset("a"), decision("a", "NET_EDGE_BELOW_MINIMUM")]);
    render(<LiveMap state={st} {...props} />);
    settle();
    fireEvent.pointerMove(screen.getByRole("img"), nodePos(st, KEY_A));
    settle();
    expect(document.querySelector(".map-tip")?.textContent).toContain("rechazo reciente: NET_EDGE_BELOW_MINIMUM");
  });

  it("describes stale data in text on the card", () => {
    const st = build([asset("a", STALE_AFTER_MS + 5000)]);
    render(<LiveMap state={st} {...props} selectedKey={KEY_A} />);
    expect((document.querySelector(".map-card") as HTMLElement).textContent).toContain("▲ sin novedades");
  });

  it("draws, flashes on a new price, and stops requesting frames when idle", () => {
    const st = build([asset("a")]);
    const { rerender } = render(<LiveMap state={st} {...props} />);
    settle();
    expect(fake.calls.fillRect).toBeGreaterThan(0);
    expect(queue.size).toBe(0); // idle: intro finished, no flashes
    // new price for a: seq goes up -> flash for ~600 ms
    clockNow = 50_000;
    const st2 = build([asset("a", 0, "1000", "solana", "0.6")], st);
    rerender(<LiveMap state={st2} {...props} />);
    expect(queue.size).toBe(1);
    flushFrame();
    expect(queue.size).toBe(1); // still flashing
    clockNow = 50_000 + 700;
    flushFrame();
    flushFrame();
    expect(queue.size).toBe(0); // flash over -> loop stops
  });

  it("does not flash on first sight nor on a re-render with the same data", () => {
    const st = build([asset("a")]);
    const { rerender } = render(<LiveMap state={st} {...props} />);
    settle();
    rerender(<LiveMap state={st} {...props} now={NOW + 1000} />);
    settle();
    expect(queue.size).toBe(0);
  });

  it("with reduced motion there is no intro or flash loop", () => {
    const st = build([asset("a")]);
    const { rerender } = render(<LiveMap state={st} {...props} reducedMotion />);
    settle(3);
    expect(queue.size).toBe(0);
    clockNow = 9000;
    rerender(<LiveMap state={build([asset("a", 0)], st)} {...props} reducedMotion />);
    settle(3);
    expect(queue.size).toBe(0);
  });

  it("pauses while the tab is hidden and resumes when it is visible", () => {
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} />);
    settle();
    let hidden = true;
    Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
    fireEvent.pointerMove(screen.getByRole("img"), { clientX: 1, clientY: 1 });
    expect(queue.size).toBe(0);
    hidden = false;
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(queue.size).toBe(1);
  });

  it("cancels the pending frame and the observer on unmount", () => {
    const disconnect = vi.fn();
    const observe = vi.fn();
    vi.stubGlobal("ResizeObserver", class {
      observe = observe;
      disconnect = disconnect;
      unobserve() {}
    });
    const st = build([asset("a")]);
    const { unmount } = render(<LiveMap state={st} {...props} />);
    expect(observe).toHaveBeenCalled();
    expect(queue.size).toBe(1);
    unmount();
    expect(disconnect).toHaveBeenCalled();
    expect(cancelled.length).toBe(1);
    expect(queue.size).toBe(0);
  });

  it("updates the aria-label at most once per second of `now`", () => {
    const st = build([asset("a", 1000)]);
    const { rerender } = render(<LiveMap state={st} {...props} />);
    const label = () => screen.getByRole("img").getAttribute("aria-label");
    expect(label()).toContain("hace 1 s");
    rerender(<LiveMap state={st} {...props} now={NOW + 400} />);
    expect(label()).toContain("hace 1 s");
    rerender(<LiveMap state={st} {...props} now={NOW + 2000} />);
    expect(label()).toContain("hace 3 s");
  });

  it("notes how many assets are not drawn", () => {
    const msgs = Array.from({ length: 305 }, (_, i) => asset(`p${i}`, 1000, String(1000 + i)));
    render(<LiveMap state={build(msgs)} {...props} />);
    expect(screen.getByText(/y 5 más/)).toBeTruthy();
  });

  it("a price-only tick does not recompute the layout nor reset the canvas", () => {
    let widthSets = 0;
    const proto = HTMLCanvasElement.prototype;
    const store = new WeakMap<object, number>();
    Object.defineProperty(proto, "width", { configurable: true, get() { return store.get(this) ?? 300; }, set(v: number) { widthSets += 1; store.set(this, v); } });
    try {
      const st = build([asset("a"), asset("b", 1000, "5000")]);
      const { rerender } = render(<LiveMap state={st} {...props} />);
      settle();
      layoutCalls.n = 0;
      widthSets = 0;
      const st2 = build([asset("a", 0, "1000", "solana", "0.9")], st);
      rerender(<LiveMap state={st2} {...props} />);
      settle();
      expect(layoutCalls.n).toBe(0);
      expect(widthSets).toBe(0);
      // a liquidity change does recompute the layout, still without clearing the canvas
      rerender(<LiveMap state={build([asset("a", 0, "9999")], st2)} {...props} />);
      expect(layoutCalls.n).toBe(1);
      expect(widthSets).toBe(0);
    } finally {
      delete (proto as unknown as Record<string, unknown>).width;
    }
  });

  const strokes = () => fake.events.filter((e) => e.op === "stroke" && e.style === "#c9d4dc" && e.lineWidth === 1.5);

  it("does not flash when a snapshot renumbers unchanged data, but does for a real new tick", () => {
    const msgs = [asset("a", 3000), asset("b", 3000, "900")];
    const st = build(msgs);
    const { rerender } = render(<LiveMap state={st} {...props} />);
    settle();
    const snap = build([...msgs].reverse(), st, "snapshot");
    expect(snap.assets.get(KEY_A)!.seq).not.toBe(st.assets.get(KEY_A)!.seq);
    fake.events.length = 0;
    rerender(<LiveMap state={snap} {...props} />);
    settle();
    expect(strokes()).toHaveLength(0);
    clockNow += 1000;
    rerender(<LiveMap state={build([asset("a", 100)], snap)} {...props} />);
    fake.events.length = 0;
    flushFrame();
    expect(strokes().length).toBeGreaterThan(0);
  });

  it("clears the hover when the pointer leaves", () => {
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} />);
    settle();
    const canvas = screen.getByRole("img");
    fireEvent.pointerMove(canvas, nodePos(st, KEY_A));
    settle();
    expect(document.querySelector(".map-tip")).not.toBeNull();
    fireEvent.pointerLeave(canvas);
    expect(document.querySelector(".map-tip")).toBeNull();
  });

  it("converts pointer coordinates with the canvas offset", () => {
    const onSelect = vi.fn();
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} onSelect={onSelect} />);
    const canvas = screen.getByRole("img");
    canvas.getBoundingClientRect = () => ({ left: 100, top: 50, width: 800, height: 480, right: 900, bottom: 530, x: 100, y: 50, toJSON() {} });
    const p = nodePos(st, KEY_A);
    fireEvent.click(canvas, p); // without the offset this misses
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(canvas, { clientX: p.clientX + 100, clientY: p.clientY + 50 });
    expect(onSelect).toHaveBeenCalledWith(KEY_A);
  });

  it("keeps the tooltip inside the stage", () => {
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} />);
    settle();
    const canvas = screen.getByRole("img");
    // the single node sits at the island centre; hover it, tooltip must be within 800x480
    fireEvent.pointerMove(canvas, nodePos(st, KEY_A));
    settle();
    const tip = document.querySelector(".map-tip") as HTMLElement;
    const left = parseInt(tip.style.left, 10);
    const top = parseInt(tip.style.top, 10);
    expect(left).toBeGreaterThanOrEqual(0);
    expect(top).toBeGreaterThanOrEqual(0);
    expect(left).toBeLessThanOrEqual(800);
    expect(top).toBeLessThanOrEqual(480);
  });

  it("does not re-render React on every pointer move inside the same node", () => {
    const st = build([asset("a")]);
    render(<LiveMap state={st} {...props} />);
    settle();
    const canvas = screen.getByRole("img");
    const p = nodePos(st, KEY_A);
    fireEvent.pointerMove(canvas, p);
    settle();
    const tip = document.querySelector(".map-tip") as HTMLElement;
    const before = tip.style.left;
    fireEvent.pointerMove(canvas, { clientX: p.clientX + 2, clientY: p.clientY });
    settle();
    expect((document.querySelector(".map-tip") as HTMLElement).style.left).toBe(before);
  });
});
