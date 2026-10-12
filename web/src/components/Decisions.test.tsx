import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyFrame, initialState } from "../store";
import { Decisions } from "./Decisions";

afterEach(cleanup);

const NOW = Date.parse("2026-10-12T10:00:00Z");
const dec = (id: string, market: string, allowed: boolean, reason: string | null, extra: Record<string, unknown> = {}, ts = "2026-10-12T09:59:00Z") => ({
  kind: "decision", ts, source: "risk", mode: "demo",
  data: { run_id: "r", intent_id: id, market_id: market, allowed, reason_code: reason, tripped_by: null, blocked_by: null, detail: null, evaluated_at: ts, ...extra },
});
const build = (messages: unknown[]) => applyFrame(initialState(), { type: "snapshot", mode: "demo", messages } as never, NOW);
const noop = () => {};

describe("Decisions", () => {
  it("shows an empty state", () => {
    render(<Decisions state={build([])} selectedMarket={null} onSelect={noop} />);
    expect(screen.getByText("Sin decisiones")).toBeTruthy();
  });

  it("marks accepted and rejected by text and symbol, reason_code verbatim", () => {
    const st = build([dec("a", "mk-a", true, null), dec("b", "mk-b", false, "Stale_Feed ")]);
    const { container } = render(<Decisions state={st} selectedMarket={null} onSelect={noop} />);
    const text = container.querySelector("tbody")!.textContent!;
    expect(text).toContain("✓");
    expect(text).toContain("aceptada");
    expect(text).toContain("✕");
    expect(text).toContain("rechazada");
    expect(container.querySelector("tbody")!.innerHTML).toContain("Stale_Feed ");
    expect(container.querySelectorAll(".decision--rejected").length).toBe(1);
    expect(container.querySelectorAll(".decision--accepted").length).toBe(1);
  });

  it("shows 'sin motivo' for a rejection without reason_code and counts it", () => {
    const { container } = render(<Decisions state={build([dec("a", "mk-a", false, null)])} selectedMarket={null} onSelect={noop} />);
    expect(container.querySelector("tbody")!.textContent).toContain("sin motivo");
    expect(screen.getByRole("list").textContent).toContain("sin motivo");
  });

  it("shows tripped_by, blocked_by and detail only when present", () => {
    const st = build([dec("a", "mk-a", false, "X", { tripped_by: "kill_switch", detail: "edge 0.001" }), dec("b", "mk-b", true, null)]);
    const { container } = render(<Decisions state={st} selectedMarket={null} onSelect={noop} />);
    const rows = container.querySelectorAll("tbody tr");
    const a = [...rows].find((r) => r.textContent!.includes("mk-a"))!;
    const b = [...rows].find((r) => r.textContent!.includes("mk-b"))!;
    expect(a.textContent).toContain("kill_switch");
    expect(a.textContent).toContain("edge 0.001");
    expect(b.querySelector(".decision__detail")).toBeNull();
  });

  it("filters to rejections only and by asset substring, case-insensitive", () => {
    const st = build([dec("a", "Alpha", true, null), dec("b", "alphabet", false, "R"), dec("c", "Beta", false, "R")]);
    const { container } = render(<Decisions state={st} selectedMarket={null} onSelect={noop} />);
    expect(container.querySelectorAll("tbody tr").length).toBe(3);
    fireEvent.click(screen.getByRole("checkbox", { name: "Solo rechazos" }));
    expect(container.querySelectorAll("tbody tr").length).toBe(2);
    fireEvent.change(screen.getByRole("textbox", { name: "Asset" }), { target: { value: "ALPHA" } });
    const rows = container.querySelectorAll("tbody tr");
    expect(rows.length).toBe(1);
    expect(rows[0].textContent).toContain("alphabet");
  });

  it("keeps the frequency list on all decisions and says so", () => {
    const st = build([dec("a", "Alpha", false, "R1"), dec("b", "Beta", false, "R2")]);
    render(<Decisions state={st} selectedMarket={null} onSelect={noop} />);
    fireEvent.change(screen.getByRole("textbox", { name: "Asset" }), { target: { value: "alpha" } });
    const list = screen.getByRole("list");
    expect(list.textContent).toContain("R1");
    expect(list.textContent).toContain("R2");
    expect(screen.getByText(/todas las decisiones/i)).toBeTruthy();
  });

  it("says when the filters leave no rows", () => {
    render(<Decisions state={build([dec("a", "Alpha", true, null)])} selectedMarket={null} onSelect={noop} />);
    fireEvent.change(screen.getByRole("textbox", { name: "Asset" }), { target: { value: "zzz" } });
    expect(screen.getByText("Ninguna decisión coincide con los filtros")).toBeTruthy();
  });

  it("keeps focus and the typed value in the asset filter across frames", () => {
    const { rerender } = render(<Decisions state={build([dec("a", "Alpha", true, null)])} selectedMarket={null} onSelect={noop} />);
    const input = screen.getByRole("textbox", { name: "Asset" }) as HTMLInputElement;
    input.focus();
    fireEvent.change(input, { target: { value: "al" } });
    rerender(<Decisions state={build([dec("a", "Alpha", true, null), dec("b", "Alps", false, "R")])} selectedMarket={null} onSelect={noop} />);
    const after = screen.getByRole("textbox", { name: "Asset" }) as HTMLInputElement;
    expect(after).toBe(input);
    expect(document.activeElement).toBe(input);
    expect(after.value).toBe("al");
    // Also across an empty frame (snapshot reset) and back.
    rerender(<Decisions state={build([])} selectedMarket={null} onSelect={noop} />);
    expect(screen.getByRole("textbox", { name: "Asset" })).toBe(input);
    expect(document.activeElement).toBe(input);
  });

  it("has caption, column scopes and the receipt-time header, newest first", () => {
    const st = build([dec("o", "mk-old", true, null, {}, "2026-10-12T09:00:00Z"), dec("n", "mk-new", true, null, {}, "2026-10-12T09:50:00Z")]);
    const { container } = render(<Decisions state={st} selectedMarket={null} onSelect={noop} />);
    expect(container.querySelector("caption")).toBeTruthy();
    expect(screen.getAllByRole("columnheader").every((h) => h.getAttribute("scope") === "col")).toBe(true);
    expect(screen.getByRole("columnheader", { name: "Hora (recepción)" })).toBeTruthy();
    expect(container.querySelectorAll("tbody tr")[0].textContent).toContain("mk-new");
  });

  it("selects by Enter and Space with the market id and marks the selected row", () => {
    const onSelect = vi.fn();
    const st = build([dec("a", "mk-a", true, null)]);
    const { rerender } = render(<Decisions state={st} selectedMarket={null} onSelect={onSelect} />);
    const row = screen.getAllByRole("row")[1];
    fireEvent.keyDown(row, { key: "Enter" });
    fireEvent.keyDown(row, { key: " " });
    expect(onSelect).toHaveBeenCalledTimes(2);
    expect(onSelect).toHaveBeenCalledWith("mk-a");
    rerender(<Decisions state={st} selectedMarket="mk-a" onSelect={onSelect} />);
    expect(screen.getAllByRole("row")[1].getAttribute("aria-current")).toBe("true");
  });

  it("caps at 200 rows with Ver más to 400, counting after filters", () => {
    const msgs = Array.from({ length: 450 }, (_, i) =>
      dec(`d${i}`, i % 2 ? "odd" : "even", false, "R", {}, new Date(Date.UTC(2026, 9, 12, 8, 0, i)).toISOString()));
    const { container } = render(<Decisions state={build(msgs)} selectedMarket={null} onSelect={noop} />);
    expect(container.querySelectorAll("tbody tr").length).toBe(200);
    expect(screen.getByTestId("row-note").textContent).toBe("Mostrando 200 de 450");
    fireEvent.click(screen.getByRole("button", { name: "Ver más" }));
    expect(container.querySelectorAll("tbody tr").length).toBe(400);
    expect(screen.queryByRole("button", { name: "Ver más" })).toBeNull();
    fireEvent.change(screen.getByRole("textbox", { name: "Asset" }), { target: { value: "odd" } });
    // The filter resets the limit to 200; the total is counted after filtering.
    expect(container.querySelectorAll("tbody tr").length).toBe(200);
    expect(screen.getByTestId("row-note").textContent).toBe("Mostrando 200 de 225");
  }, 20_000);

  it("resets the row limit when a filter changes", () => {
    const msgs = Array.from({ length: 450 }, (_, i) =>
      dec(`d${i}`, "even", false, "R", {}, new Date(Date.UTC(2026, 9, 12, 8, 0, i)).toISOString()));
    const { container } = render(<Decisions state={build(msgs)} selectedMarket={null} onSelect={noop} />);
    fireEvent.click(screen.getByRole("button", { name: "Ver más" }));
    expect(container.querySelectorAll("tbody tr").length).toBe(400);
    fireEvent.change(screen.getByRole("textbox", { name: "Asset" }), { target: { value: "eve" } });
    expect(container.querySelectorAll("tbody tr").length).toBe(200);
  });

  it("trims the Asset filter", () => {
    const st = build([dec("a", "Alpha", true, null), dec("b", "Beta", true, null)]);
    const { container } = render(<Decisions state={st} selectedMarket={null} onSelect={noop} />);
    fireEvent.change(screen.getByRole("textbox", { name: "Asset" }), { target: { value: "  alpha " } });
    expect(container.querySelectorAll("tbody tr").length).toBe(1);
  });

  it("keeps a real 'sin motivo' reason_code apart from the no-reason bucket", () => {
    const st = build([dec("a", "m1", false, "sin motivo"), dec("b", "m2", false, null)]);
    render(<Decisions state={st} selectedMarket={null} onSelect={noop} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("treats a non-boolean allowed as neither accepted nor rejected", () => {
    const st = build([dec("a", "m-odd", "false" as never, "R"), dec("b", "m-rej", false, "R2")]);
    const { container } = render(<Decisions state={st} selectedMarket={null} onSelect={noop} />);
    const odd = [...container.querySelectorAll("tbody tr")].find((r) => r.textContent!.includes("m-odd"))!;
    expect(odd.textContent).not.toContain("rechazada");
    expect(odd.textContent).not.toContain("aceptada");
    expect(odd.querySelector(".decision--unknown")!.textContent).toBe("—");
    expect(screen.getByRole("list").textContent).not.toContain("R ");
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    fireEvent.click(screen.getByRole("checkbox", { name: "Solo rechazos" }));
    expect(container.querySelectorAll("tbody tr").length).toBe(1);
    expect(container.querySelector("tbody")!.textContent).toContain("m-rej");
  });
});
