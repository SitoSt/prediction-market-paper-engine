import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyFrame, initialState, type FeedState } from "../store";
import { STALE_AFTER_MS } from "../derive";
import { Assets } from "./Assets";

const moneyCalls = vi.hoisted(() => ({ n: 0 }));
vi.mock("../format", async (orig) => {
  const actual = await orig<typeof import("../format")>();
  return {
    ...actual,
    money: (...args: Parameters<typeof actual.money>) => {
      moneyCalls.n += 1;
      return actual.money(...args);
    },
    price: (...args: Parameters<typeof actual.price>) => {
      moneyCalls.n += 1;
      return actual.price(...args);
    },
  };
});

afterEach(cleanup);

const NOW = Date.parse("2026-10-12T10:00:00Z");
const tick = (pool: string, over: Record<string, unknown> = {}, ts = "2026-10-12T09:59:50Z") => ({
  kind: "asset_tick",
  ts,
  source: "demo",
  mode: "demo",
  data: {
    network: "solana", pool_address: pool, name: `${pool} / SOL`, price_usd: "0.5", liquidity_usd: "1000",
    fdv_usd: "5000", pool_created_at: "2026-10-01T00:00:00+00:00", source: "geckoterminal", ...over,
  },
});
const build = (messages: unknown[], base: FeedState = initialState(), type = "snapshot") =>
  applyFrame(base, { type, mode: "demo", messages } as never, NOW);
const names = (c: HTMLElement) => [...c.querySelectorAll("tbody tr")].map((r) => r.querySelector("th")?.textContent ?? "");
const props = { now: NOW, selectedKey: null, onSelect: () => {} };

describe("Assets", () => {
  it("shows an empty state", () => {
    render(<Assets state={build([])} {...props} />);
    expect(screen.getByText("Sin assets")).toBeTruthy();
  });

  it("never shows a tiny non-zero price as zero", () => {
    const { container } = render(
      <Assets state={build([tick("a", { price_usd: "5.907e-8" }), tick("b", { price_usd: "8.49e-15" })])} {...props} />,
    );
    const text = container.textContent ?? "";
    expect(text).toContain("0,00000005907");
    expect(text).toContain("8,49e-15");
  });

  it("isolates and cleans untrusted names", () => {
    const { container } = render(<Assets state={build([tick("a", { name: "\u202EtreM / SOL" })])} {...props} />);
    const bdi = container.querySelector("tbody th bdi");
    expect(bdi?.textContent).toBe("treM / SOL");
    expect(container.textContent).not.toContain("\u202E");
  });

  it("tells apart assets that share a displayed name", () => {
    const { container } = render(
      <Assets
        state={build([
          tick("AAAA1111zzzzWXYZ", { name: "Same / SOL" }),
          tick("BBBB2222yyyyQRST", { name: "Same / SOL" }),
          tick("c", { name: "Other / SOL" }),
        ])}
        {...props}
      />,
    );
    const cells = names(container);
    expect(cells.filter((t) => t.includes("Same / SOL · AAAA…WXYZ")).length).toBe(1);
    expect(cells.filter((t) => t.includes("Same / SOL · BBBB…QRST")).length).toBe(1);
    expect(cells.find((t) => t.includes("Other / SOL"))).not.toContain("·");
  });

  it("has the columns, a caption and the reception note", () => {
    const { container } = render(<Assets state={build([tick("a")])} {...props} />);
    const heads = screen.getAllByRole("columnheader").map((h) => h.textContent);
    for (const h of ["Nombre", "Red", "Precio (USD)", "Liquidez (USD)", "FDV (USD)", "Fuente"]) {
      expect(heads.some((t) => t?.includes(h))).toBe(true);
    }
    expect(heads.some((t) => t?.includes("Último dato"))).toBe(true);
    expect(container.querySelector("caption")?.textContent).toContain("según la recepción del dato");
  });

  it("sorts by liquidity descending by default, with missing last", () => {
    const state = build([
      tick("small", { liquidity_usd: "9.5" }),
      tick("none", { liquidity_usd: null }),
      tick("big", { liquidity_usd: "1E+4" }),
      tick("mid", { liquidity_usd: "100" }),
    ]);
    const { container } = render(<Assets state={state} {...props} />);
    expect(names(container).map((n) => n.replace(/^.*?(\w+) \/ SOL$/, "$1"))).toEqual(["big", "mid", "small", "none"]);
    const th = screen.getByRole("columnheader", { name: /Liquidez/ });
    expect(th.getAttribute("aria-sort")).toBe("descending");
    expect(screen.getByRole("columnheader", { name: /Precio/ }).getAttribute("aria-sort")).toBe("none");
  });

  it("re-sorts from a header button and toggles direction, keeping focus", () => {
    const state = build([tick("b", { price_usd: "2" }), tick("a", { price_usd: "10" }), tick("c", { price_usd: null })]);
    const { container } = render(<Assets state={state} {...props} />);
    const btn = screen.getByRole("button", { name: /Precio/ });
    btn.focus();
    fireEvent.click(btn);
    expect(screen.getByRole("columnheader", { name: /Precio/ }).getAttribute("aria-sort")).toBe("descending");
    expect(names(container)[0]).toContain("a /");
    fireEvent.click(btn);
    expect(screen.getByRole("columnheader", { name: /Precio/ }).getAttribute("aria-sort")).toBe("ascending");
    const order = names(container);
    expect(order[0]).toContain("b /");
    expect(order[2]).toContain("c /"); // null still last
    expect(document.activeElement).toBe(btn);
  });

  it("keeps focus on the header button across frames", () => {
    const first = build([tick("a")]);
    const { rerender } = render(<Assets state={first} {...props} />);
    const btn = screen.getByRole("button", { name: /Fuente/ });
    btn.focus();
    rerender(<Assets state={build([tick("a", { price_usd: "3" }, "2026-10-12T09:59:55Z")], first, "delta")} {...props} />);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /Fuente/ }));
  });

  it("sorts text columns case-insensitively and by age", () => {
    const state = build([
      tick("x", { name: "beta" }, "2026-10-12T09:50:00Z"),
      tick("y", { name: "Alpha" }, "2026-10-12T09:59:00Z"),
    ]);
    const { container } = render(<Assets state={state} {...props} />);
    fireEvent.click(screen.getByRole("button", { name: /Nombre/ }));
    expect(names(container)).toEqual(["Alpha", "beta"]);
    fireEvent.click(screen.getByRole("button", { name: /Último dato/ }));
    expect(screen.getByRole("columnheader", { name: /Último dato/ }).getAttribute("aria-sort")).toBe("ascending");
    expect(names(container)).toEqual(["Alpha", "beta"]); // newest first
  });

  it("shows freshness as text and symbol, from the message ts", () => {
    const state = build([
      tick("fresh", {}, "2026-10-12T09:59:50Z"),
      tick("old", { liquidity_usd: "1" }, "2026-10-12T09:50:00Z"),
    ]);
    render(<Assets state={state} {...props} />);
    const [fresh, old] = screen.getAllByRole("row").slice(1);
    expect(fresh.textContent).toContain("●");
    expect(fresh.textContent).toContain("hace 10 s");
    expect(old.textContent).toContain("▲");
    expect(old.textContent).toContain("antiguo");
    expect(old.textContent).toContain("hace 10 min");
  });

  it("shows dashes for missing values and formats decimals from text", () => {
    render(<Assets state={build([tick("a", { price_usd: "1E-7", fdv_usd: null })])} {...props} />);
    const row = screen.getAllByRole("row")[1];
    expect(row.textContent).toContain("0,0000001");
    expect(row.textContent).toContain("—");
  });

  it("selects by the store key with click and Enter, and marks the selected row", () => {
    const onSelect = vi.fn();
    const state = build([tick("p1")]);
    const key = [...state.assets.keys()][0];
    const { rerender } = render(<Assets state={state} now={NOW} selectedKey={null} onSelect={onSelect} />);
    fireEvent.keyDown(screen.getAllByRole("row")[1], { key: "Enter" });
    expect(onSelect).toHaveBeenCalledWith(key);
    rerender(<Assets state={state} now={NOW} selectedKey={key} onSelect={onSelect} />);
    const row = screen.getAllByRole("row")[1];
    expect(row.getAttribute("aria-current")).toBe("true");
    expect(within(row).getByText("Seleccionada:")).toBeTruthy();
  });

  it("caps at 300 rows with a note and no Ver más", () => {
    const msgs = Array.from({ length: 350 }, (_, i) => tick(`p${i}`, { liquidity_usd: String(i) }));
    const { container } = render(<Assets state={build(msgs)} {...props} />);
    expect(container.querySelectorAll("tbody tr").length).toBe(300);
    expect(screen.getByTestId("row-note").textContent).toBe("Mostrando 300 de 350");
    expect(screen.queryByRole("button", { name: "Ver más" })).toBeNull();
  });

  it("does not re-render rows whose asset did not change", () => {
    const msgs = Array.from({ length: 20 }, (_, i) => tick(`p${i}`, { liquidity_usd: String(i) }));
    const first = build(msgs);
    const { rerender } = render(<Assets state={first} {...props} />);
    const calls = moneyCalls.n;
    expect(calls).toBeGreaterThan(0);
    // delta changing one asset only, same `now`
    const second = build([tick("p3", { price_usd: "9" }, "2026-10-12T09:59:55Z")], first, "delta");
    rerender(<Assets state={second} {...props} />);
    // one row renders price/liquidity/fdv = 3 money calls (+ none for the rest)
    expect(moneyCalls.n - calls).toBe(3);
    // identical state again: nothing re-renders
    const before = moneyCalls.n;
    rerender(<Assets state={{ ...second }} {...props} />);
    expect(moneyCalls.n).toBe(before);
  });

  it("ignores a malformed asset without breaking", () => {
    const bad = { ...tick("z"), data: { network: "solana", pool_address: "z", price_usd: 5 } };
    render(<Assets state={build([bad as never])} {...props} />);
    expect(screen.getAllByRole("row").length).toBe(2);
  });

  it("flips to antiguo only strictly after STALE_AFTER_MS", () => {
    const at = (ms: number) => new Date(NOW - ms).toISOString();
    const st = build([tick("exact", {}, at(STALE_AFTER_MS)), tick("over", {}, at(STALE_AFTER_MS + 1))]);
    const { container } = render(<Assets state={st} {...props} />);
    const row = (name: string) => [...container.querySelectorAll("tbody tr")].find((r) => r.textContent!.includes(name))!;
    expect(row("exact").textContent).toContain("al día");
    expect(row("over").textContent).toContain("antiguo");
  });

  it("sorts an empty name by the pool address it shows", () => {
    const st = build([tick("zeta", { name: "Mid" }), tick("pool-a", { name: "" }), tick("pool-z", { name: "" })]);
    const { container } = render(<Assets state={st} {...props} />);
    fireEvent.click(screen.getByRole("button", { name: /Nombre/ }));
    expect(names(container)).toEqual(["Mid", "pool-a", "pool-z"]);
  });
});
