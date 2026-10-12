import { describe, expect, it } from "vitest";
import { wsUrl } from "./endpoint";

describe("wsUrl", () => {
  it("uses wss on https pages", () => {
    expect(wsUrl({ protocol: "https:", host: "example.com" })).toBe("wss://example.com/ws");
  });
  it("uses ws on http pages and keeps the port", () => {
    expect(wsUrl({ protocol: "http:", host: "127.0.0.1:8765" })).toBe("ws://127.0.0.1:8765/ws");
  });
});
