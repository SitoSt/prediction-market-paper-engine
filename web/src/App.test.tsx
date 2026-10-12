import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { applyFrame, initialState, type FeedState } from "./store";

HTMLCanvasElement.prototype.getContext = (() => null) as never;

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const NOW = Date.parse("2026-10-12T10:00:00Z");
const iso = "2026-10-12T09:59:55Z";
const msg = (kind: string, data: Record<string, unknown>) => ({ kind, ts: iso, source: "demo", mode: "synthetic", data });
const asset = (pool: string) => msg("asset_tick", {
  network: "solana", pool_address: pool, name: `${pool} / SOL`, price_usd: "0.5", liquidity_usd: "1000", fdv_usd: "5000", source: "geckoterminal",
});
const position = (market: string) => msg("position", {
  run_id: "r1", market_id: market, token_id: "t", outcome: "yes", quantity: "1", cost_basis: "1", realized_pnl: "0", updated_at: iso,
});
const build = (messages: unknown[], base: FeedState = initialState()) =>
  applyFrame(base, { type: "snapshot", mode: "synthetic", messages } as never, NOW);

const feedOf = (state: FeedState, disconnectedSince: number | null = null) => () => ({ state, disconnectedSince });

describe("App", () => {
  it("renders every panel heading and the mode label with initialState", () => {
    render(<App feed={feedOf(initialState())} clock={() => NOW} />);
    for (const name of ["Cartera", "Posiciones", "Operaciones", "Decisiones", "Assets", "Vista central: pipeline 3D y mapa de assets"]) {
      expect(screen.getAllByRole("heading", { name }).length).toBeGreaterThan(0);
    }
    expect(screen.getByText("PAPER")).toBeTruthy();
    expect(document.getElementById("assets-table")).toBeTruthy();
  });

  it("mounts the centre stage (view tabs) instead of the bare map", () => {
    render(<App feed={feedOf(initialState())} clock={() => NOW} />);
    expect(screen.getByRole("tablist", { name: "Vista central" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Mapa" })).toBeTruthy();
  });

  it("shows each section title exactly once (no nested duplicate panels)", () => {
    render(<App feed={feedOf(build([asset("p1")]))} clock={() => NOW} />);
    for (const name of ["Cartera", "Posiciones", "Operaciones", "Decisiones", "Assets"]) {
      expect(screen.getAllByRole("heading", { name })).toHaveLength(1);
    }
    expect(new Set([...document.querySelectorAll("[id]")].map((e) => e.id)).size).toBe(document.querySelectorAll("[id]").length);
  });

  it("has one h1 and a banner landmark that is not inside main", () => {
    render(<App feed={feedOf(initialState())} clock={() => NOW} />);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    const banner = screen.getByRole("banner");
    expect(banner.closest("main")).toBeNull();
    expect(screen.getByRole("main")).toBeTruthy();
  });

  it("shows the synthetic mode label", () => {
    render(<App feed={feedOf(build([asset("p1")]))} clock={() => NOW} />);
    expect(screen.getAllByText(/SINTÉTICO/i).length).toBeGreaterThan(0);
  });

  it("distinguishes connecting from offline", () => {
    const { unmount } = render(<App feed={feedOf(initialState(), null)} clock={() => NOW} />);
    expect(screen.queryByText(/sin conexión/i)).toBeNull();
    unmount();
    render(<App feed={feedOf(initialState(), NOW - 60000)} clock={() => NOW} />);
    expect(screen.getAllByText(/sin conexión/i).length).toBeGreaterThan(0);
  });

  it("syncs selection between a market row and its asset row", () => {
    const state = build([asset("poolA"), asset("poolB"), position("poolB")]);
    const { container } = render(<App feed={feedOf(state)} clock={() => NOW} />);
    const selected = () => [...container.querySelectorAll(".row--selected")];
    expect(selected()).toHaveLength(0);
    // Selecting a position selects the asset with that pool address.
    const posRow = container.querySelector("[data-panel-id='positions'] tbody tr.row") as HTMLElement;
    fireEvent.click(posRow);
    const assetSel = container.querySelectorAll("#assets-table .row--selected");
    expect(assetSel).toHaveLength(1);
    expect(assetSel[0].textContent).toContain("poolB");
    // Selecting another asset moves the market selection to its pool.
    const rowA = [...container.querySelectorAll("#assets-table tbody tr.row")].find((r) => r.textContent?.includes("poolA")) as HTMLElement;
    fireEvent.click(rowA);
    expect(container.querySelectorAll("[data-panel-id='positions'] .row--selected")).toHaveLength(0);
    expect(container.querySelectorAll("#assets-table .row--selected")[0].textContent).toContain("poolA");
  });

  it("clears the selection when the asset disappears", () => {
    let state = build([asset("poolA")]);
    const feed = () => ({ state, disconnectedSince: null });
    const { container, rerender } = render(<App feed={feed} clock={() => NOW} />);
    fireEvent.click(container.querySelector("#assets-table tbody tr.row") as HTMLElement);
    expect(container.querySelectorAll("#assets-table .row--selected")).toHaveLength(1);
    state = build([asset("poolZ")]);
    rerender(<App feed={feed} clock={() => NOW} />);
    expect(container.querySelectorAll("#assets-table .row--selected")).toHaveLength(0);
  });

  it("ticks once a second and cleans its interval on unmount", () => {
    vi.useFakeTimers();
    const clock = vi.fn(() => NOW);
    const { unmount } = render(<App feed={feedOf(initialState())} clock={clock} />);
    expect(vi.getTimerCount()).toBeGreaterThan(0);
    const before = clock.mock.calls.length;
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(clock.mock.calls.length).toBeGreaterThanOrEqual(before + 3);
    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
