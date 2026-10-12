import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initialState } from "../store";
import type { Pipeline3DProps } from "../scene3d/Pipeline3D";
import { CenterStage, METRIC_KEY, resetIntroForTests } from "./CenterStage";

const factory = vi.hoisted(() => ({ calls: 0, props: null as unknown }));
vi.mock("../scene3d/Pipeline3D", () => {
  factory.calls += 0;
  return {
    get default() {
      factory.calls += 1;
      return (p: Pipeline3DProps) => {
        factory.props = p;
        return <div data-testid="scene3d">escena</div>;
      };
    },
  };
});
vi.mock("./LiveMap", () => ({ LiveMap: () => <div data-testid="map2d">mapa</div> }));

const store = new Map<string, string>();
const base = { state: initialState(), now: 0, selectedKey: null, onSelect: () => {} };
const yes = () => true;
const no = () => false;

beforeEach(() => {
  store.clear();
  factory.calls = 0;
  resetIntroForTests();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
  });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("CenterStage", () => {
  // First on purpose: the lazy import is cached once it has resolved.
  it("shows the map while the 3D chunk loads", () => {
    render(<CenterStage {...base} hasWebGL={yes} />);
    expect(screen.getByTestId("map2d")).toBeTruthy();
  });

  it("defaults to 3D with WebGL and persists the choice", async () => {
    render(<CenterStage {...base} hasWebGL={yes} />);
    expect(screen.getByRole("tab", { name: "Pipeline 3D" }).getAttribute("aria-selected")).toBe("true");
    await screen.findByTestId("scene3d");
    fireEvent.click(screen.getByRole("tab", { name: "Mapa" }));
    expect(store.get("pe.center.view")).toBe("map");
    expect(screen.getByTestId("map2d")).toBeTruthy();
    expect(screen.queryByTestId("scene3d")).toBeNull();
  });

  it("defaults to the map under prefers-reduced-motion", () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener() {}, removeEventListener() {} }));
    render(<CenterStage {...base} hasWebGL={yes} />);
    expect(screen.getByRole("tab", { name: "Mapa" }).getAttribute("aria-selected")).toBe("true");
  });

  it("uses the persisted choice", () => {
    store.set("pe.center.view", "map");
    render(<CenterStage {...base} hasWebGL={yes} />);
    expect(screen.getByRole("tab", { name: "Mapa" }).getAttribute("aria-selected")).toBe("true");
  });

  it("falls back to the map without WebGL, even if 3D was persisted", () => {
    store.set("pe.center.view", "3d");
    render(<CenterStage {...base} hasWebGL={no} />);
    const t3 = screen.getByRole("tab", { name: /Pipeline 3D/ });
    expect(t3.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Este navegador no ofrece WebGL: se usa el mapa")).toBeTruthy();
    expect(screen.getByTestId("map2d")).toBeTruthy();
    fireEvent.click(t3);
    expect(screen.getByTestId("map2d")).toBeTruthy();
    expect(factory.calls).toBe(0);
  });

  it("does not request the 3D module while the map tab is active", async () => {
    render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    cleanup();
    factory.calls = 0;
    store.set("pe.center.view", "map");
    render(<CenterStage {...base} hasWebGL={yes} />);
    expect(factory.calls).toBe(0);
  });

  it("supports arrows, Home and End with roving tabindex", () => {
    render(<CenterStage {...base} hasWebGL={yes} />);
    const t3 = screen.getByRole("tab", { name: "Pipeline 3D" });
    const map = screen.getByRole("tab", { name: "Mapa" });
    expect(t3.getAttribute("tabindex")).toBe("0");
    expect(map.getAttribute("tabindex")).toBe("-1");
    fireEvent.keyDown(t3, { key: "ArrowRight" });
    expect(map.getAttribute("aria-selected")).toBe("true");
    expect(map.getAttribute("tabindex")).toBe("0");
    expect(document.activeElement).toBe(map);
    fireEvent.keyDown(map, { key: "Home" });
    expect(t3.getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(t3, { key: "End" });
    expect(map.getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(map, { key: "ArrowLeft" });
    expect(t3.getAttribute("aria-selected")).toBe("true");
  });

  it("forwards the resolved reducedMotion and links the disabled tab to its notice", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener() {}, removeEventListener() {} }));
    store.set("pe.center.view", "3d");
    const { unmount } = render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    expect((factory.props as Pipeline3DProps).reducedMotion).toBe(true);
    unmount();
    render(<CenterStage {...base} hasWebGL={no} />);
    const t3 = screen.getByRole("tab", { name: /Pipeline 3D/ });
    const note = document.getElementById(t3.getAttribute("aria-describedby") ?? "none");
    expect(note?.textContent).toBe("Este navegador no ofrece WebGL: se usa el mapa");
  });

  it("follows OS reduced-motion changes at runtime and cleans up; an explicit prop wins", async () => {
    let listener: (() => void) | null = null;
    let matches = false;
    let removed = 0;
    vi.stubGlobal("matchMedia", () => ({
      get matches() {
        return matches;
      },
      addEventListener: (_t: string, f: () => void) => {
        listener = f;
      },
      removeEventListener: () => {
        removed++;
      },
    }));
    store.set("pe.center.view", "3d");
    const { unmount } = render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    expect((factory.props as Pipeline3DProps).reducedMotion).toBe(false);
    matches = true;
    act(() => listener!());
    expect((factory.props as Pipeline3DProps).reducedMotion).toBe(true);
    unmount();
    expect(removed).toBe(1);
    const again = render(<CenterStage {...base} hasWebGL={yes} reducedMotion={false} />);
    await screen.findByTestId("scene3d");
    act(() => listener?.());
    expect((factory.props as Pipeline3DProps).reducedMotion).toBe(false);
    again.unmount();
  });

  it("links tabs and tabpanel by id", () => {
    render(<CenterStage {...base} hasWebGL={yes} />);
    const panel = screen.getByRole("tabpanel");
    const t3 = screen.getByRole("tab", { name: "Pipeline 3D" });
    expect(t3.getAttribute("aria-controls")).toBe(panel.id);
    expect(panel.getAttribute("aria-labelledby")).toBe(t3.id);
  });

  it("switches to the map with a notice when the context is lost and disables 3D", async () => {
    render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    act(() => (factory.props as Pipeline3DProps).onContextLost());
    expect(screen.getByRole("status").textContent).toBe("Se perdió el contexto gráfico: se usa el mapa");
    expect(screen.getByTestId("map2d")).toBeTruthy();
    expect(screen.getByRole("tab", { name: /Pipeline 3D/ }).getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(screen.getByRole("tab", { name: /Pipeline 3D/ }));
    expect(screen.getByRole("tab", { name: "Mapa" }).getAttribute("aria-selected")).toBe("true");
    await waitFor(() => expect(store.get("pe.center.view")).not.toBe("3d"));
  });

  it("renders a labelled metric selector only in the 3D view and passes the metric down", async () => {
    render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    const sel = screen.getByRole("combobox", { name: "Eje vertical" }) as HTMLSelectElement;
    expect([...sel.options].map((o) => o.textContent)).toEqual(["Liquidez", "Precio relativo", "Antigüedad del dato"]);
    expect(sel.value).toBe("liquidity");
    expect((factory.props as Pipeline3DProps).metric).toBe("liquidity");
    fireEvent.change(sel, { target: { value: "relativePrice" } });
    expect(store.get(METRIC_KEY)).toBe("relativePrice");
    expect((factory.props as Pipeline3DProps).metric).toBe("relativePrice");
    fireEvent.click(screen.getByRole("tab", { name: "Mapa" }));
    expect(screen.queryByRole("combobox", { name: "Eje vertical" })).toBeNull();
  });

  it("restores the persisted metric and ignores garbage or blocked storage", async () => {
    store.set(METRIC_KEY, "age");
    const { unmount } = render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    expect((factory.props as Pipeline3DProps).metric).toBe("age");
    unmount();
    store.set(METRIC_KEY, "nope");
    render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    expect((factory.props as Pipeline3DProps).metric).toBe("liquidity");
    cleanup();
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    });
    render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    fireEvent.change(screen.getByRole("combobox", { name: "Eje vertical" }), { target: { value: "age" } });
    expect((factory.props as Pipeline3DProps).metric).toBe("age");
  });

  it("plays the 3D intro only the first time the view mounts in the page session", async () => {
    render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    expect((factory.props as Pipeline3DProps).intro).toBe(true);
    fireEvent.click(screen.getByRole("tab", { name: "Mapa" }));
    fireEvent.click(screen.getByRole("tab", { name: "Pipeline 3D" }));
    await screen.findByTestId("scene3d");
    expect((factory.props as Pipeline3DProps).intro).toBe(false);
    cleanup();
    render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    expect((factory.props as Pipeline3DProps).intro).toBe(false);
    resetIntroForTests();
    cleanup();
    render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    expect((factory.props as Pipeline3DProps).intro).toBe(true);
  });

  it("keeps the intro for a re-render of the same mounted view", async () => {
    const { rerender } = render(<CenterStage {...base} hasWebGL={yes} />);
    await screen.findByTestId("scene3d");
    rerender(<CenterStage {...base} now={5} hasWebGL={yes} />);
    expect((factory.props as Pipeline3DProps).intro).toBe(true);
  });
});
