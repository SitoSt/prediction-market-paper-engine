import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { resetIntroForTests } from "./components/CenterStage";
import type { Pipeline3DProps } from "./scene3d/Pipeline3D";
import { applyFrame, initialState } from "./store";

const seen = vi.hoisted(() => ({ props: null as unknown }));
vi.mock("./scene3d/webgl", () => ({ hasWebGL: () => true }));
vi.mock("./scene3d/Pipeline3D", () => ({
  default: (p: Pipeline3DProps) => {
    seen.props = p;
    return (
      <div data-testid="scene3d" data-selected={p.selectedKey ?? ""}>
        <button type="button" onClick={() => p.onSelect("solana\u001fpoolA")}>
          pick A
        </button>
        <button type="button" onClick={() => p.onDeselect?.()}>
          drop
        </button>
      </div>
    );
  },
}));

HTMLCanvasElement.prototype.getContext = (() => null) as never;
const NOW = Date.parse("2026-10-12T10:00:00Z");
const iso = "2026-10-12T09:59:55Z";
const asset = (pool: string) => ({
  kind: "asset_tick", ts: iso, source: "demo", mode: "synthetic",
  data: { network: "solana", pool_address: pool, name: `${pool} / SOL`, price_usd: "0.5", liquidity_usd: "1000", fdv_usd: "5000", source: "geckoterminal" },
});
const state = applyFrame(initialState(), { type: "snapshot", mode: "synthetic", messages: [asset("poolA"), asset("poolB")] } as never, NOW);
const store = new Map<string, string>();

beforeEach(() => {
  store.clear();
  resetIntroForTests();
  vi.stubGlobal("localStorage", { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("App with the 3D view", () => {
  it("shares one selection between the 3D view, the map and the tables", async () => {
    const { container } = render(<App feed={() => ({ state, disconnectedSince: null })} clock={() => NOW} />);
    await screen.findByTestId("scene3d");
    fireEvent.click(screen.getByText("pick A"));
    await waitFor(() => expect(screen.getByTestId("scene3d").getAttribute("data-selected")).toBe("solana\u001fpoolA"));
    expect(container.querySelectorAll("#assets-table .row--selected")).toHaveLength(1);
    fireEvent.click(screen.getByRole("tab", { name: "Mapa" }));
    expect(container.querySelectorAll("#assets-table .row--selected")).toHaveLength(1);
    fireEvent.click(screen.getByRole("tab", { name: "Pipeline 3D" }));
    await screen.findByTestId("scene3d");
    expect(screen.getByTestId("scene3d").getAttribute("data-selected")).toBe("solana\u001fpoolA");
    expect((seen.props as Pipeline3DProps).intro).toBe(false);
  });

  it("selecting an asset row selects it in the 3D view, and the 3D can deselect", async () => {
    const { container } = render(<App feed={() => ({ state, disconnectedSince: null })} clock={() => NOW} />);
    await screen.findByTestId("scene3d");
    const rowB = [...container.querySelectorAll("#assets-table tbody tr.row")].find((r) => r.textContent?.includes("poolB")) as HTMLElement;
    fireEvent.click(rowB);
    expect(screen.getByTestId("scene3d").getAttribute("data-selected")).toBe("solana\u001fpoolB");
    fireEvent.click(screen.getByText("drop"));
    expect(container.querySelectorAll(".row--selected")).toHaveLength(0);
  });
});
