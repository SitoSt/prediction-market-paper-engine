import { describe, expect, it } from "vitest";
import type { Entry } from "../store";
import type { StageInfo } from "./stages";
import { nodeStatusText, nodeTooltipInfo } from "./tooltip";

const NOW = Date.parse("2026-10-12T10:00:00Z");
const entry = (data: Record<string, unknown>, ts = "2026-10-12T09:59:30Z"): Entry => ({
  msg: { type: "asset_tick", ts, data } as never,
  ts: Date.parse(ts),
  seq: 1,
});
const info = (p: Partial<StageInfo> = {}): StageInfo => ({ stage: "sources", rejected: false, reasonCode: null, stale: false, lastEventTs: null, ...p });
const data = { name: "‮treM / SOL", network: "solana", pool_address: "P1", price_usd: "0.00012345", liquidity_usd: "12345.678" };

describe("nodeTooltipInfo", () => {
  it("builds the strings with displayName, price(), money() and the message age", () => {
    const t = nodeTooltipInfo(entry(data), info(), NOW);
    expect(t.name).toBe("‮treM / SOL"); // raw: NodeTooltip strips bidi controls at the display boundary
    expect(t.network).toBe("solana");
    expect(t.price).toBe("0,0001234");
    expect(t.liquidity).toMatch(/^12\D345,67$/);
    expect(t.ageText).toBe("hace 30 s");
    expect(t.stageLabel).toBe("Fuentes");
    expect(t.reasonCode).toBeNull();
    expect(t.status).toBe("Vigilando");
  });

  it("shows the rejection code verbatim and 'sin motivo' without one", () => {
    expect(nodeTooltipInfo(entry(data), info({ stage: "risk", rejected: true, reasonCode: "MIN_EDGE_x" }), NOW).reasonCode).toBe("MIN_EDGE_x");
    const none = nodeTooltipInfo(entry(data), info({ stage: "risk", rejected: true, reasonCode: null }), NOW);
    expect(none.reasonCode).toBe("sin motivo");
    expect(none.stageLabel).toBe("Riesgo");
    expect(none.status).toBe("Rechazo reciente");
  });

  it("says position / stale in words and shows missing data as a dash, never zero", () => {
    const t = nodeTooltipInfo(entry({ pool_address: "P2" }, "bad-ts"), info({ stage: "ledger", stale: true }), NOW);
    expect(t.name).toBe("P2");
    expect(t.price).toBe("—");
    expect(t.liquidity).toBe("—");
    expect(t.ageText).toBe("sin dato");
    expect(t.stageLabel).toBe("Ledger");
    expect(t.status).toBe("Posición abierta · Datos obsoletos");
  });

  it("treats an asset without stage info as stale in Fuentes", () => {
    const t = nodeTooltipInfo(entry(data), undefined, NOW);
    expect(t.stageLabel).toBe("Fuentes");
    expect(t.status).toBe("Datos obsoletos");
    expect(nodeStatusText(undefined)).toBe("Datos obsoletos");
  });
});
