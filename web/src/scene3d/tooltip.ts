// Pure text model of the hover tooltip of a 3D node. The caller (Pipeline3D)
// owns the pointer position; this only turns an asset's latest message and its
// inferred stage into display strings. Money and prices stay text.

import { messageAge, NO_REASON } from "../derive";
import { ageText, money, price } from "../format";
import type { Entry } from "../store";
import { STAGE_LABELS, type StageInfo } from "./stages";

export interface NodeTooltipInfo {
  name: string;
  network: string;
  price: string;
  liquidity: string;
  ageText: string;
  stageLabel: string;
  reasonCode?: string | null; // verbatim; NO_REASON when rejected without a code
  status: string; // words, never only colour or shape
}

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

// Status in words. Flags combine (an open position can also be stale).
export function nodeStatusText(info: Pick<StageInfo, "stage" | "rejected" | "stale"> | undefined): string {
  if (!info) return "Datos obsoletos";
  const parts: string[] = [];
  if (info.rejected) parts.push("Rechazo reciente");
  if (info.stage === "ledger") parts.push("Posición abierta");
  if (info.stale) parts.push("Datos obsoletos");
  return parts.length > 0 ? parts.join(" · ") : "Vigilando";
}

export function nodeTooltipInfo(entry: Entry, stageInfo: StageInfo | undefined, now: number): NodeTooltipInfo {
  const d = entry.msg.data;
  const rejected = stageInfo?.rejected === true;
  return {
    name: str(d.name) ?? str(d.pool_address) ?? "—", // raw: NodeTooltip strips bidi controls (the only place)
    network: str(d.network) ?? "—",
    price: price(typeof d.price_usd === "string" ? d.price_usd : null),
    liquidity: money(typeof d.liquidity_usd === "string" ? d.liquidity_usd : null),
    ageText: ageText(messageAge(entry.msg, now)),
    stageLabel: STAGE_LABELS[stageInfo?.stage ?? "sources"],
    reasonCode: rejected ? (stageInfo?.reasonCode ?? NO_REASON) : null,
    status: nodeStatusText(stageInfo),
  };
}
