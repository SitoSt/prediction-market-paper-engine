import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { EquityPoint } from "../store";
import { EquityCurve } from "./EquityCurve";

afterEach(cleanup);

const BASE = Date.parse("2026-10-12T10:00:00Z");
const pts = (values: string[]): EquityPoint[] => values.map((value, i) => ({ ts: BASE + i * 60_000, value }));

describe("EquityCurve", () => {
  it("shows a placeholder with fewer than two points", () => {
    render(<EquityCurve series={pts(["10"])} />);
    expect(screen.getByText("Aún no hay curva")).toBeTruthy();
    expect(document.querySelector("svg")).toBeNull();
  });

  it("draws one 2px unfilled line and a table with every point", () => {
    const { container } = render(<EquityCurve series={pts(["100", "100.5", "99.25"])} />);
    const line = container.querySelector("polyline")!;
    expect(line.getAttribute("fill")).toBe("none");
    expect(line.getAttribute("stroke-width")).toBe("2");
    expect(line.getAttribute("stroke")).toBe("var(--niebla)");
    const details = container.querySelector("details")!;
    expect(details.querySelectorAll("tbody tr")).toHaveLength(3);
    expect(details.textContent).toContain("99,25");
    expect(details.textContent).toContain("100,5");
  });

  it("a flat series still draws (no division by zero)", () => {
    const { container } = render(<EquityCurve series={pts(["5", "5"])} />);
    expect(container.querySelector("polyline")!.getAttribute("points")).not.toMatch(/NaN|Infinity/);
  });

  it("shows a tooltip when a point takes keyboard focus", () => {
    const { container } = render(<EquityCurve series={pts(["1", "2", "3"])} />);
    const point = container.querySelector("circle[tabindex='0']") as SVGCircleElement;
    expect(point).toBeTruthy();
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.focus(point);
    expect(screen.getByRole("tooltip").textContent).toContain("1");
    fireEvent.blur(point);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("a stale focused point does not throw when the series shrinks or shifts", () => {
    const { container, rerender } = render(<EquityCurve series={pts(["1", "2", "3"])} />);
    fireEvent.focus(container.querySelectorAll("circle[tabindex='0']")[2]);
    expect(screen.getByRole("tooltip")).toBeTruthy();
    rerender(<EquityCurve series={pts(["5"])} />);
    expect(screen.getByText("Aún no hay curva")).toBeTruthy();
    const later = [7, 8, 9].map((v, i) => ({ ts: BASE + 10_000_000 + i * 60_000, value: String(v) }));
    expect(() => rerender(<EquityCurve series={later} />)).not.toThrow();
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("non-finite plot values fall back to the middle without NaN", () => {
    const { container } = render(<EquityCurve series={pts(["1E999", "1E999"])} />);
    expect(container.querySelector("polyline")!.getAttribute("points")).not.toMatch(/NaN|Infinity/);
  });
});
