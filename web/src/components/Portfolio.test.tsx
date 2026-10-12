import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { applyFrame, initialState } from "../store";
import { Portfolio } from "./Portfolio";

afterEach(cleanup);

const NOW = Date.parse("2026-10-12T10:00:00Z");
const m = (kind: string, ts: string, data: Record<string, unknown>) => ({ kind, ts, source: "t", mode: "demo", data });
const pf = (run: string, cash: string, reserved: string, ts = "2026-10-12T09:59:00Z") =>
  m("portfolio", ts, { run_id: run, cash, reserved, eur_per_quote: null, conversion_at: null, updated_at: ts });
const health = (run: string, strategy: string | null) =>
  m("health", "2026-10-12T09:59:00Z", {
    scope: "run", run_id: run, strategy, status: "running", stop_reason: null,
    started_at: "2026-10-12T09:00:00Z", ended_at: null, bankroll: "100",
  });
const pos = (run: string, token: string, pnl: string | null) =>
  m("position", "2026-10-12T09:59:00Z", {
    run_id: run, market_id: "m", token_id: token, outcome: "YES", quantity: "1", cost_basis: "1", realized_pnl: pnl,
  });
const build = (messages: unknown[]) => applyFrame(initialState(), { type: "snapshot", mode: "demo", messages } as never, NOW);

describe("Portfolio run status", () => {
  const withStatus = (status: string, stop: string | null) =>
    m("health", "2026-10-12T09:59:00Z", { scope: "run", run_id: "r1", strategy: "complete_set", status, stop_reason: stop });

  it("marks a failed run in text and symbol with its stop reason", () => {
    render(<Portfolio state={build([pf("r1", "10", "5"), withStatus("failed", "feed_lost")])} now={NOW} />);
    const el = screen.getByTestId("run-status");
    expect(el.textContent).toBe("✕ Terminó con error: feed_lost");
    expect(el.getAttribute("data-state")).toBe("failed");
  });

  it("shows a running run neutrally and shows nothing without run health", () => {
    const { unmount } = render(<Portfolio state={build([pf("r1", "10", "5"), withStatus("running", null)])} now={NOW} />);
    expect(screen.getByTestId("run-status").textContent).toBe("Ejecución: running");
    expect(screen.getByTestId("run-status").getAttribute("data-state")).toBe("neutral");
    unmount();
    render(<Portfolio state={build([pf("r1", "10", "5")])} now={NOW} />);
    expect(screen.queryByTestId("run-status")).toBeNull();
  });
});

describe("Portfolio", () => {
  it("shows an empty state without portfolios", () => {
    render(<Portfolio state={build([])} now={NOW} />);
    expect(screen.getByText("Sin datos de cartera")).toBeTruthy();
  });

  it("one tab per run, labelled by strategy else run_id, never summed", () => {
    const st = build([pf("r1", "10", "5"), pf("r2", "20", "1"), health("r1", "complete_set")]);
    render(<Portfolio state={st} now={NOW} />);
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(["complete_set", "r2"]);
    expect(screen.getByText("15")).toBeTruthy();
    expect(screen.queryByText("36")).toBeNull();
    fireEvent.click(tabs[1]);
    expect(screen.getByText("21")).toBeTruthy();
  });

  it("adds cash and reserved as exact decimal text and carries the honest label", () => {
    render(<Portfolio state={build([pf("r1", "0.1", "0.2")])} now={NOW} />);
    expect(screen.getByText("0,3")).toBeTruthy();
    expect(screen.getByText("Efectivo más reservado, sin valorar posiciones a mercado")).toBeTruthy();
  });

  it("PnL is a dash when absent or partly missing, and a signed sum when complete", () => {
    const { unmount } = render(<Portfolio state={build([pf("r1", "1", "1"), pos("r1", "a", null)])} now={NOW} />);
    expect(screen.getByTestId("pnl").textContent).toBe("—");
    unmount();
    render(<Portfolio state={build([pf("r1", "1", "1"), pos("r1", "a", "1.5"), pos("r1", "b", "-0.25")])} now={NOW} />);
    expect(screen.getByTestId("pnl").textContent).toBe("+1,25");
  });

  it("does not invent a currency", () => {
    const { container } = render(<Portfolio state={build([pf("r1", "1", "1")])} now={NOW} />);
    expect(container.textContent).not.toMatch(/€|EUR|USD|SOL/);
  });

  it("implements the tab keyboard pattern with roving tabindex", () => {
    render(<Portfolio state={build([pf("r1", "1", "0"), pf("r2", "2", "0"), pf("r3", "3", "0")])} now={NOW} />);
    const tabs = () => screen.getAllByRole("tab");
    expect(tabs().map((t) => t.getAttribute("tabindex"))).toEqual(["0", "-1", "-1"]);
    fireEvent.keyDown(tabs()[0], { key: "ArrowLeft" });
    expect(tabs()[2].getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(tabs()[2]);
    fireEvent.keyDown(tabs()[2], { key: "ArrowRight" });
    expect(tabs()[0].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(tabs()[0], { key: "End" });
    expect(tabs()[2].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(tabs()[2], { key: "Home" });
    expect(tabs()[0].getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tabpanel").getAttribute("tabindex")).toBe("0");
  });

  it("builds DOM ids without the raw run_id", () => {
    render(<Portfolio state={build([pf("run with spaces #1", "1", "0")])} now={NOW} />);
    const tab = screen.getByRole("tab");
    expect(tab.id).not.toMatch(/\s|#/);
    expect(screen.getByRole("tabpanel").getAttribute("aria-labelledby")).toBe(tab.id);
    expect(tab.getAttribute("aria-controls")).toBe(screen.getByRole("tabpanel").id);
  });
});
