// Plain-DOM hover tooltip for a 3D node (not WebGL: accessible and cheap).
// Text comes from nodeTooltipInfo; here the untrusted name is stripped of bidi
// controls once more and isolated in <bdi>. Clamped inside the stage with the
// 2D map's tooltipPosition.

import { displayName } from "../format";
import { tooltipPosition } from "../map/scene";
import type { NodeTooltipInfo } from "./tooltip";

export interface NodeTooltipProps {
  info: NodeTooltipInfo | null;
  x: number;
  y: number;
  stage: { width: number; height: number };
}

export default function NodeTooltip({ info, x, y, stage }: NodeTooltipProps) {
  if (!info) return null;
  const pos = tooltipPosition(x, y, stage.width, stage.height);
  const hasReason = info.reasonCode !== undefined && info.reasonCode !== null;
  return (
    <div
      className="map-tip node-tip"
      role="tooltip"
      id="node-tooltip"
      style={{ left: Math.round(pos.x), top: Math.round(pos.y) }}
    >
      <p>
        <strong>
          <bdi>{displayName(info.name)}</bdi>
        </strong>
        , <bdi>{displayName(info.network)}</bdi>
      </p>
      <dl>
        <div>
          <dt>Precio</dt>
          <dd>{info.price}</dd>
        </div>
        <div>
          <dt>Liquidez</dt>
          <dd>{info.liquidity}</dd>
        </div>
        <div>
          <dt>Dato</dt>
          <dd>{info.ageText}</dd>
        </div>
        <div>
          <dt>Etapa inferida</dt>
          <dd>{info.stageLabel}</dd>
        </div>
      </dl>
      <p>{info.status}</p>
      {hasReason ? <p>Motivo: <code>{displayName(info.reasonCode ?? "")}</code></p> : null}
    </div>
  );
}
