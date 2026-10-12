import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Panel } from "./Panel";

// Node's own experimental localStorage can shadow jsdom's, so tests install
// an in-memory store explicitly.
function memoryStorage() {
  const map = new Map<string, string>();
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => void map.set(k, v),
    removeItem: (k: string) => void map.delete(k),
    clear: () => map.clear(),
  };
}

beforeEach(() => {
  vi.stubGlobal("localStorage", memoryStorage());
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function setup() {
  return render(
    <Panel id="portfolio" title="Cartera">
      <button type="button">dentro</button>
    </Panel>,
  );
}

describe("Panel", () => {
  it("renders a section with an h2 title and the content open", () => {
    setup();
    const heading = screen.getByRole("heading", { level: 2, name: "Cartera" });
    expect(heading).toBeTruthy();
    const toggle = screen.getByRole("button", { name: /Cartera/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const region = document.getElementById(toggle.getAttribute("aria-controls")!);
    expect(region).toBeTruthy();
    expect(region!.hidden).toBe(false);
    expect(screen.getByRole("button", { name: "dentro" })).toBeTruthy();
  });

  it("collapses on click, hides the content and stores 1", async () => {
    setup();
    const toggle = screen.getByRole("button", { name: /Cartera/ });
    await userEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(document.getElementById(toggle.getAttribute("aria-controls")!)!.hidden).toBe(true);
    expect(screen.queryByRole("button", { name: "dentro" })).toBeNull();
    expect(window.localStorage.getItem("pe.panel.portfolio")).toBe("1");
    await userEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(window.localStorage.getItem("pe.panel.portfolio")).toBe("0");
  });

  it("toggles with the keyboard", async () => {
    setup();
    const toggle = screen.getByRole("button", { name: /Cartera/ });
    await userEvent.tab();
    expect(document.activeElement).toBe(toggle);
    await userEvent.keyboard("{Enter}");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    await userEvent.keyboard(" ");
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
  });

  it("starts collapsed when storage says 1", () => {
    window.localStorage.setItem("pe.panel.portfolio", "1");
    setup();
    expect(screen.getByRole("button", { name: /Cartera/ }).getAttribute("aria-expanded")).toBe("false");
  });

  it("still works when localStorage throws", async () => {
    const blocked = () => {
      throw new Error("blocked");
    };
    vi.stubGlobal("localStorage", { getItem: blocked, setItem: blocked });
    setup();
    const toggle = screen.getByRole("button", { name: /Cartera/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    await userEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
  });

  it("builds unique DOM ids per instance even with the same id prop", () => {
    const { container } = render(
      <>
        <Panel id="same" title="A">a</Panel>
        <Panel id="same" title="B">b</Panel>
      </>,
    );
    const bodies = [...container.querySelectorAll(".panel__body")].map((b) => b.id);
    expect(new Set(bodies).size).toBe(2);
    for (const b of container.querySelectorAll("[aria-controls]")) {
      expect(container.querySelector(`[id="${b.getAttribute("aria-controls")}"]`)).not.toBeNull();
    }
  });
});
