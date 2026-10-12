import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyFrame, initialState } from "../store";
import { Positions } from "./Positions";

afterEach(cleanup);

const NOW = Date.parse("2026-10-12T10:00:00Z");
const pos = (market: string, extra: Record<string, unknown> = {}, ts = "2026-10-12T09:59:00Z") => ({
  kind: "position", ts, source: "t", mode: "demo",
  data: {
    run_id: "r", market_id: market, token_id: market + "-t", outcome: "YES", quantity: "10.5", cost_basis: "1234.5",
    realized_pnl: null, updated_at: ts, exposed: true, potential_loss: "1", mark_price: null, marked_at: null, ...extra,
  },
});
const build = (messages: unknown[]) => applyFrame(initialState(), { type: "snapshot", mode: "demo", messages } as never, NOW);

describe("Positions", () => {
  it("shows an empty state", () => {
    render(<Positions state={build([])} selectedMarket={null} onSelect={() => {}} />);
    expect(screen.getByText("Sin posiciones")).toBeTruthy();
  });

  it("has a caption, column scopes, dashes for null and signed neutral PnL", () => {
    render(<Positions state={build([pos("a"), pos("b", { realized_pnl: "-0.25", mark_price: "0.4" })])} selectedMarket={null} onSelect={() => {}} />);
    expect(screen.getByRole("table").querySelector("caption")).toBeTruthy();
    expect(screen.getAllByRole("columnheader").every((h) => h.getAttribute("scope") === "col")).toBe(true);
    const rows = screen.getAllByRole("row").slice(1);
    const a = within(rows.find((r) => r.textContent?.includes("a-") || r.textContent?.startsWith("a"))!);
    expect(a.getAllByText("—").length).toBe(2);
    expect(screen.getByText("−0,25")).toBeTruthy();
    expect(screen.getAllByText("1 234,5").length).toBe(2);
  });

  it("newest first", () => {
    render(<Positions state={build([pos("old", {}, "2026-10-12T09:00:00Z"), pos("new", {}, "2026-10-12T09:50:00Z")])} selectedMarket={null} onSelect={() => {}} />);
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows[0].textContent).toContain("new");
  });

  it("selects with Enter and Space and a click, and marks the selected row beyond colour", () => {
    const onSelect = vi.fn();
    const { rerender } = render(<Positions state={build([pos("m1")])} selectedMarket={null} onSelect={onSelect} />);
    const row = screen.getAllByRole("row")[1];
    expect(row.getAttribute("tabindex")).toBe("0");
    fireEvent.keyDown(row, { key: "Enter" });
    fireEvent.keyDown(row, { key: " " });
    fireEvent.click(row);
    expect(onSelect).toHaveBeenCalledTimes(3);
    expect(onSelect).toHaveBeenCalledWith("m1");
    rerender(<Positions state={build([pos("m1")])} selectedMarket="m1" onSelect={onSelect} />);
    const sel = screen.getAllByRole("row")[1];
    expect(sel.getAttribute("aria-current")).toBe("true");
    expect(sel.textContent).toContain("Seleccionada");
  });

  it("caps at 200 rows, Ver más raises to 400 and no further", () => {
    const msgs = Array.from({ length: 450 }, (_, i) => pos(`m${i}`, {}, new Date(Date.UTC(2026, 9, 12, 8, 0, i)).toISOString()));
    const { container } = render(<Positions state={build(msgs)} selectedMarket={null} onSelect={() => {}} />);
    expect(container.querySelectorAll("tbody tr").length).toBe(200);
    expect(screen.getByTestId("row-note").textContent).toBe("Mostrando 200 de 450");
    fireEvent.click(screen.getByRole("button", { name: "Ver más" }));
    expect(container.querySelectorAll("tbody tr").length).toBe(400);
    expect(screen.getByTestId("row-note").textContent).toBe("Mostrando 400 de 450");
    expect(screen.queryByRole("button", { name: "Ver más" })).toBeNull();
  }, 20_000);
});
