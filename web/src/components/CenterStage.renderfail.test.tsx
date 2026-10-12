import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initialState } from "../store";
import { CenterStage } from "./CenterStage";

vi.mock("../scene3d/Pipeline3D", () => ({
  default: () => {
    throw new Error("scene render failed");
  },
}));
vi.mock("./LiveMap", () => ({ LiveMap: () => <div data-testid="map2d">mapa</div> }));
const base = { state: initialState(), now: 0, selectedKey: null, onSelect: () => {} };

beforeEach(() => {
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: () => {} });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("CenterStage error boundary", () => {
  it("falls back to the map with a notice", async () => {
    render(<CenterStage {...base} hasWebGL={() => true} />);
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("No se pudo cargar la vista 3D: se usa el mapa"));
    expect(screen.getByTestId("map2d")).toBeTruthy();
    const t3 = screen.getByRole("tab", { name: /Pipeline 3D/ });
    expect(t3.getAttribute("aria-disabled")).toBe("true");
    expect(t3.getAttribute("aria-describedby")).toBeTruthy();
  });
});
