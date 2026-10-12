import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import NodeTooltip from "./NodeTooltip";
import type { NodeTooltipInfo } from "./tooltip";

afterEach(cleanup);
const base: NodeTooltipInfo = {
  name: "‮treM / SOL",
  network: "solana",
  price: "0,5",
  liquidity: "1.000,00",
  ageText: "hace 3 s",
  stageLabel: "Riesgo",
  reasonCode: "MIN_EDGE",
  status: "Rechazo reciente",
};
const stage = { width: 800, height: 600 };

describe("NodeTooltip", () => {
  it("renders nothing without info", () => {
    const { container } = render(<NodeTooltip info={null} x={10} y={10} stage={stage} />);
    expect(container.firstChild).toBeNull();
  });

  it("is a tooltip with the content, the bidi name stripped and wrapped in <bdi>", () => {
    render(<NodeTooltip info={base} x={100} y={100} stage={stage} />);
    const tip = screen.getByRole("tooltip");
    const bdi = tip.querySelector("bdi")!;
    expect(bdi.textContent).toBe("treM / SOL");
    expect(tip.textContent).not.toMatch(/[‪-‮⁦-⁩]/);
    for (const t of ["solana", "0,5", "1.000,00", "hace 3 s", "Riesgo", "Rechazo reciente", "MIN_EDGE"]) expect(tip.textContent).toContain(t);
    expect(tip.querySelector("code")?.textContent).toBe("MIN_EDGE");
  });

  it("strips bidi controls from the reason code", () => {
    render(<NodeTooltip info={{ ...base, reasonCode: "‮EDGE‬" }} x={100} y={100} stage={stage} />);
    expect(screen.getByRole("tooltip").querySelector("code")?.textContent).toBe("EDGE");
  });

  it("omits the reason when there is none", () => {
    render(<NodeTooltip info={{ ...base, reasonCode: null }} x={100} y={100} stage={stage} />);
    expect(screen.getByRole("tooltip").querySelector("code")).toBeNull();
  });

  it("sits right-below the pointer and is clamped inside the stage", () => {
    const { rerender } = render(<NodeTooltip info={base} x={100} y={100} stage={stage} />);
    let s = screen.getByRole("tooltip").style;
    expect([s.left, s.top]).toEqual(["114px", "114px"]);
    rerender(<NodeTooltip info={base} x={790} y={590} stage={stage} />);
    s = screen.getByRole("tooltip").style;
    expect(parseInt(s.left)).toBeLessThanOrEqual(800 - 240);
    expect(parseInt(s.top)).toBeLessThanOrEqual(600 - 130);
    rerender(<NodeTooltip info={base} x={0} y={0} stage={{ width: 100, height: 50 }} />);
    s = screen.getByRole("tooltip").style;
    expect(parseInt(s.left)).toBeGreaterThanOrEqual(0);
    expect(parseInt(s.top)).toBeGreaterThanOrEqual(0);
  });
});
