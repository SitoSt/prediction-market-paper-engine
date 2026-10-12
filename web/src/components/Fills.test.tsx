import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyFrame, initialState } from "../store";
import { Fills } from "./Fills";

afterEach(cleanup);

const NOW = Date.parse("2026-10-12T10:00:00Z");
const m = (data: Record<string, unknown>, ts = "2026-10-12T09:59:00Z") => ({ kind: "fill", ts, source: "t", mode: "demo", data });
const engine = (id: string, ts?: string) =>
  m({ run_id: "r", fill_id: id, intent_id: "i", market_id: "mk-" + id, token_id: "t", filled_at: ts ?? "2026-10-12T09:59:00Z", quantity: "2.5", price: "0.4", fee: "1E-7" }, ts);
const meme = (id: string, ts?: string) =>
  m({ run_id: "r", trade_id: id, pool_address: "pool-" + id, side: "buy", status: "filled", reason: null, quantity: "100", usd_amount: "5", price_usd: null, fee_usd: "0.01", executed_at: ts ?? "2026-10-12T09:59:00Z" }, ts);
const build = (messages: unknown[]) => applyFrame(initialState(), { type: "snapshot", mode: "demo", messages } as never, NOW);

describe("Fills", () => {
  it("shows an empty state", () => {
    render(<Fills state={build([])} selectedMarket={null} onSelect={() => {}} />);
    expect(screen.getByText("Sin operaciones")).toBeTruthy();
  });

  it("normalises engine fills and meme trades into one row shape", () => {
    render(<Fills state={build([engine("f1"), meme("t1")])} selectedMarket={null} onSelect={() => {}} />);
    expect(screen.getByText("mk-f1")).toBeTruthy();
    expect(screen.getByText("pool-t1")).toBeTruthy();
    expect(screen.getByText("Compra")).toBeTruthy();
    expect(screen.getByText("filled")).toBeTruthy();
    expect(screen.getByText("0,0000001")).toBeTruthy();
    expect(screen.getByText("0,01")).toBeTruthy();
    // meme price_usd null shows a dash, never zero
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(1);
  });

  it("has a caption and column scopes, newest first", () => {
    render(<Fills state={build([engine("old", "2026-10-12T09:00:00Z"), engine("new", "2026-10-12T09:50:00Z")])} selectedMarket={null} onSelect={() => {}} />);
    expect(screen.getByRole("table").querySelector("caption")).toBeTruthy();
    expect(screen.getAllByRole("columnheader").every((h) => h.getAttribute("scope") === "col")).toBe(true);
    expect(screen.getAllByRole("row")[1].textContent).toContain("mk-new");
  });

  it("selects by Enter with the asset id and marks the selected row", () => {
    const onSelect = vi.fn();
    const { rerender } = render(<Fills state={build([meme("t1")])} selectedMarket={null} onSelect={onSelect} />);
    fireEvent.keyDown(screen.getAllByRole("row")[1], { key: "Enter" });
    expect(onSelect).toHaveBeenCalledWith("pool-t1");
    rerender(<Fills state={build([meme("t1")])} selectedMarket="pool-t1" onSelect={onSelect} />);
    expect(screen.getAllByRole("row")[1].getAttribute("aria-current")).toBe("true");
  });

  it("caps at 200 rows with Ver más to 400", () => {
    const msgs = Array.from({ length: 450 }, (_, i) => engine(`f${i}`, new Date(Date.UTC(2026, 9, 12, 8, 0, i)).toISOString()));
    const { container } = render(<Fills state={build(msgs)} selectedMarket={null} onSelect={() => {}} />);
    expect(container.querySelectorAll("tbody tr").length).toBe(200);
    expect(screen.getByTestId("row-note").textContent).toBe("Mostrando 200 de 450");
    fireEvent.click(screen.getByRole("button", { name: "Ver más" }));
    expect(container.querySelectorAll("tbody tr").length).toBe(400);
    expect(screen.queryByRole("button", { name: "Ver más" })).toBeNull();
  }, 20_000);

  it("shows the message ts, not the data time, so the column matches the sort", () => {
    const at = (iso: string, id: string, filledAt: string) =>
      m({ run_id: "r", fill_id: id, market_id: "mk-" + id, filled_at: filledAt, quantity: "1", price: "1", fee: "0" }, iso);
    // Later message ts carries the EARLIER data time.
    const st = build([at("2026-10-12T09:10:00Z", "a", "2020-01-01T00:00:00Z"), at("2026-10-12T09:20:00Z", "b", "2019-01-01T00:00:00Z")]);
    const { container } = render(<Fills state={st} selectedMarket={null} onSelect={() => {}} />);
    const rows = container.querySelectorAll("tbody tr");
    expect(rows[0].textContent).toContain("mk-b");
    const clock = (iso: string) => {
      const d = new Date(iso);
      const two = (n: number) => String(n).padStart(2, "0");
      return `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`;
    };
    expect(rows[0].querySelector("th")!.textContent).toBe(clock("2026-10-12T09:20:00Z"));
    expect(rows[1].querySelector("th")!.textContent).toBe(clock("2026-10-12T09:10:00Z"));
    expect(screen.getByRole("columnheader", { name: "Hora (recepción)" })).toBeTruthy();
  });
});
