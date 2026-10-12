import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { applyFrame, initialState, setConnected, type FeedState } from "../store";
import type { Mode } from "../wire";
import { TopBar } from "./TopBar";

afterEach(cleanup);

const NOW = Date.parse("2026-10-12T10:00:00Z");

function build(mode: Mode, messages: unknown[] = [], connected = true, dropped = 0): FeedState {
  let s = applyFrame(initialState(), { type: "snapshot", mode, messages } as never, NOW);
  s = setConnected(s, connected);
  return { ...s, dropped };
}

function webHealth(sources: unknown[], errors: unknown = 0) {
  return {
    kind: "health",
    ts: "2026-10-12T09:59:50Z",
    source: "web",
    mode: "demo",
    data: { scope: "web", sources, errors },
  };
}

describe("TopBar", () => {
  it("always shows PAPER and the fixed notice", () => {
    render(<TopBar state={build("live")} disconnectedSince={null} now={NOW} />);
    expect(screen.getByText("PAPER")).toBeTruthy();
    expect(screen.getByText("Sin evaluación válida hasta el nuevo corte")).toBeTruthy();
    expect(screen.queryByText(/DEMO/)).toBeNull();
    expect(screen.queryByText(/SINTÉTICO/)).toBeNull();
  });

  it("labels demo and synthetic modes", () => {
    const { unmount } = render(<TopBar state={build("demo")} disconnectedSince={null} now={NOW} />);
    expect(screen.getByText("DEMO (datos grabados)")).toBeTruthy();
    unmount();
    render(<TopBar state={build("synthetic")} disconnectedSince={null} now={NOW} />);
    expect(screen.getByText("SINTÉTICO (datos inventados)")).toBeTruthy();
  });

  it("shows connecting when never connected", () => {
    render(<TopBar state={build("demo", [], false)} disconnectedSince={null} now={NOW} />);
    expect(screen.getByText("Conectando…")).toBeTruthy();
  });

  it("shows the disconnect time and dims the rest", () => {
    const since = Date.parse("2026-10-12T09:58:00Z");
    const { container } = render(<TopBar state={build("demo", [], false)} disconnectedSince={since} now={NOW} />);
    expect(screen.getByText(/^Sin conexión desde \d\d:\d\d:\d\d$/)).toBeTruthy();
    expect(container.querySelector("[aria-disabled='true']")).not.toBeNull();
  });

  it("keeps a persistent status region and labels stale numbers in text when offline", () => {
    const { container, rerender } = render(<TopBar state={build("demo")} disconnectedSince={null} now={NOW} />);
    const region = container.querySelector("[role='status']");
    expect(region).not.toBeNull();
    expect(region?.textContent).toBe("");
    rerender(<TopBar state={build("demo", [], false)} disconnectedSince={NOW - 5000} now={NOW} />);
    expect(container.querySelector("[role='status']")).toBe(region);
    expect(region?.textContent).toMatch(/Sin conexión/);
    expect(screen.getByText("Datos no actuales")).toBeTruthy();
    // no opacity-based dimming: contrast stays at AA
    expect(container.querySelector("[style*='opacity']")).toBeNull();
  });

  it("is not dimmed while connected", () => {
    const { container } = render(<TopBar state={build("demo")} disconnectedSince={null} now={NOW} />);
    expect(container.querySelector("[aria-disabled='true']")).toBeNull();
  });

  it("shows per-source freshness with text labels", () => {
    const state = build("demo", [
      webHealth([
        { source: "polymarket", last_recorded: "2026-10-12T09:59:55Z", state: "ok" },
        { source: "geckoterminal", last_recorded: "2026-10-12T09:50:00Z", state: "ok" },
        { source: "dexscreener", last_recorded: null, state: "empty" },
      ]),
    ]);
    render(<TopBar state={state} disconnectedSince={null} now={NOW} />);
    const ok = screen.getByText("polymarket").closest("li")!;
    expect(ok.textContent).toContain("ok");
    expect(ok.textContent).toContain("hace 5 s");
    const stale = screen.getByText("geckoterminal").closest("li")!;
    expect(stale.textContent).toContain("sin novedades hace 10 min");
    const empty = screen.getByText("dexscreener").closest("li")!;
    expect(empty.textContent).toContain("sin datos");
    // Shape differs per state, not only color.
    const symbols = [ok, stale, empty].map((li) => li.querySelector(".src__symbol")!.textContent);
    expect(new Set(symbols).size).toBe(3);
  });

  it("shows dropped counter only when above zero, summing web and server errors", () => {
    const { unmount } = render(<TopBar state={build("demo", [webHealth([], 0)])} disconnectedSince={null} now={NOW} />);
    expect(screen.queryByText(/Datos descartados/)).toBeNull();
    unmount();
    render(<TopBar state={build("demo", [webHealth([], 3)], true, 2)} disconnectedSince={null} now={NOW} />);
    expect(screen.getByText("Datos descartados: 5")).toBeTruthy();
  });

  it("ignores a non-numeric errors field", () => {
    render(<TopBar state={build("demo", [webHealth([], "x")], true, 0)} disconnectedSince={null} now={NOW} />);
    expect(screen.queryByText(/Datos descartados/)).toBeNull();
  });

  it("shows honest dashes for heartbeat, kill switch and api usage", () => {
    render(<TopBar state={build("demo")} disconnectedSince={null} now={NOW} />);
    const hb = screen.getByText("Latido del operador").parentElement!;
    expect(hb.textContent).toContain("—");
    expect(hb.getAttribute("title")).toBe("Disponible cuando el operador v2 grabe su latido (W4)");
    const ks = screen.getByText("Kill switch").parentElement!;
    expect(ks.getAttribute("title")).toBe("Disponible cuando el operador v2 grabe su latido (W4)");
    expect(screen.getByText(/Uso de API/).parentElement!.textContent).toContain("—");
  });

  it("shows api usage of the latest month only, with the month", () => {
    const api = (month: string, calls: number) => ({
      kind: "health",
      ts: "2026-10-12T09:59:00Z",
      source: "web",
      mode: "demo",
      data: { scope: "api_calls", month, provider: "geckoterminal", calls },
    });
    render(<TopBar state={build("demo", [api("2026-09", 99), api("2026-10", 42)])} disconnectedSince={null} now={NOW} />);
    const text = screen.getByText(/Uso de API/).parentElement!.textContent!;
    expect(text).toContain("Uso de API (2026-10)");
    expect(text).toContain("geckoterminal: 42");
    expect(text).not.toContain("99");
  });

  it("labels a source in error with text and its own symbol", () => {
    const state = build("demo", [
      webHealth([
        { source: "a", last_recorded: null, state: "error: boom" },
        { source: "b", last_recorded: null, state: "empty" },
      ]),
    ]);
    render(<TopBar state={state} disconnectedSince={null} now={NOW} />);
    const a = screen.getByText("a").closest("li")!;
    const b = screen.getByText("b").closest("li")!;
    expect(a.textContent).toContain("con error");
    expect(a.textContent).not.toContain("sin datos");
    expect(a.querySelector(".src__symbol")!.textContent).not.toBe(b.querySelector(".src__symbol")!.textContent);
  });
});
