// The 3D pipeline view: composes the scene parts (Scene3D, Nodes, Pulses), the
// DOM overlays (tooltip, reject labels, HUD, legend) and the accessible
// alternatives (keyboard, hidden asset list, summary label, table link).
// GSAP only moves the camera pose (focus on a selection, entry) and fades HUD
// counters (opacity); it never touches nodes. Under reduced motion nothing is
// tweened: the camera jumps. Paused = the scene stops rendering, data keeps
// flowing into the state.

import { useGSAP } from "@gsap/react";
import { gsap } from "gsap";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { assetLabel, duplicateNames } from "../derive";
import { ageText, displayName } from "../format";
import type { FeedState } from "../store";
import { cameraBoundsFor, focusTarget, quantizeAspect, type Pose } from "./camera";
import NodeTooltip from "./NodeTooltip";
import Nodes from "./Nodes";
import { createPlacementMemo, sceneExtents, type Metric, type Node3D } from "./placement3d";
import Pulses from "./PulseLayer";
import type { PulseStatsValue } from "./PulseLayer";
import { PulseStats, RejectLabelController, RejectLabels } from "./RejectLabels";
import Scene3D, { type SceneApi } from "./Scene3D";
import { assetStages, STAGE_LABELS, STAGES, type StageInfo } from "./stages";
import { nodeTooltipInfo } from "./tooltip";

export interface Pipeline3DProps {
  state: FeedState;
  now: number; // wall time, epoch ms (data age)
  selectedKey: string | null;
  onSelect: (key: string) => void;
  onDeselect?: () => void;
  reducedMotion?: boolean;
  clock?: () => number;
  onContextLost: () => void;
  metric?: Metric;
  intro?: boolean; // camera entry sequence on mount (default true)
}

export const LIST_SIZE = 20;
export const PAUSED_TEXT = "Animación en pausa; los datos siguen llegando";
export const HINT_TEXT = "F centrar · R recentrar · Espacio pausar · Esc soltar";
export const OUT_OF_VIEW_NOTICE = "El asset seleccionado está fuera de la vista 3D (máximo 300 assets); consúltalo en la tabla";
export const NOTICE_MS = 5000;
export const ZOOM_HINT_TEXT = "Ctrl + rueda para acercar";
export const FOCUS_SECONDS = 0.7;
export const INTRO_SECONDS = 1.4;
export const INTRO_DISTANCE_FACTOR = 1.3; // entry starts this many times further than home
const DEFAULT_SIZE = { width: 800, height: 480 };

function prefersReducedMotion(): boolean {
  try {
    return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

// Keep the previous map when nothing visible changed, so the placement is not
// recomputed every second just because `now` ticked.
function sameStages(a: ReadonlyMap<string, StageInfo>, b: ReadonlyMap<string, StageInfo>): boolean {
  if (a.size !== b.size) return false;
  for (const [k, v] of b) {
    const o = a.get(k);
    if (!o || o.stage !== v.stage || o.rejected !== v.rejected || o.stale !== v.stale || o.reasonCode !== v.reasonCode || o.lastEventTs !== v.lastEventTs) return false;
  }
  return true;
}

interface PlainPose {
  px: number;
  py: number;
  pz: number;
  tx: number;
  ty: number;
  tz: number;
}
const toPlain = (p: Pose): PlainPose => ({ px: p.position.x, py: p.position.y, pz: p.position.z, tx: p.target.x, ty: p.target.y, tz: p.target.z });
const fromPlain = (o: PlainPose): Pose => ({ position: { x: o.px, y: o.py, z: o.pz }, target: { x: o.tx, y: o.ty, z: o.tz } });

function isTypingTarget(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null;
  if (!el || typeof el.tagName !== "string") return false;
  return /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) || el.isContentEditable === true;
}

export default function Pipeline3D({ state, now, selectedKey, onSelect, onDeselect, reducedMotion, onContextLost, metric = "liquidity", intro = true }: Pipeline3DProps) {
  const uid = useId();
  const hintId = `${uid}-hint`;

  // Reduced motion: a prop wins, otherwise follow the OS setting while open.
  const [mediaReduced, setMediaReduced] = useState(prefersReducedMotion);
  const reduced = reducedMotion ?? mediaReduced;
  useEffect(() => {
    if (reducedMotion !== undefined || typeof window.matchMedia !== "function") return;
    let mq: MediaQueryList;
    try {
      mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    } catch {
      return;
    }
    const onChange = (): void => setMediaReduced(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [reducedMotion]);

  const rootRef = useRef<HTMLDivElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [api, setApi] = useState<SceneApi | null>(null);
  const [userPaused, setUserPaused] = useState(false);
  const [hover, setHover] = useState<{ key: string; x: number; y: number } | null>(null);
  const [pulseStats, setPulseStats] = useState<PulseStatsValue>({ merged: 0, possiblyLost: 0, active: 0 });
  const [notice, setNotice] = useState("");
  const noticeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const showNotice = useCallback((text: string): void => {
    if (noticeTimer.current !== null) clearTimeout(noticeTimer.current);
    setNotice(text);
    noticeTimer.current = setTimeout(() => setNotice(""), NOTICE_MS);
  }, []);
  useEffect(() => () => {
    if (noticeTimer.current !== null) clearTimeout(noticeTimer.current);
  }, []);
  const [clearHoverToken, setClearHoverToken] = useState(0);
  const [pointerIn, setPointerIn] = useState(false);
  const [stageFocused, setStageFocused] = useState(false);
  const [size, setSize] = useState(DEFAULT_SIZE);
  const controller = useMemo(() => new RejectLabelController(), []);
  controller.reducedMotion = reduced;

  // Data: stage per asset at most once per second or when its inputs change.
  const second = Math.floor(now / 1000);
  const prevStages = useRef<Map<string, StageInfo> | null>(null);
  const stages = useMemo(() => {
    const next = assetStages(state, second * 1000);
    if (prevStages.current && sameStages(prevStages.current, next)) return prevStages.current;
    prevStages.current = next;
    return next;
  }, [state.assets, state.decisions, state.fills, state.positions, second]); // eslint-disable-line react-hooks/exhaustive-deps
  // Placement is memoised on what it depends on, so price-only ticks keep the same nodes array.
  const placeMemo = useMemo(createPlacementMemo, []);
  const { nodes, hidden } = useMemo(() => placeMemo(state.assets, stages, { metric, now }), [placeMemo, state.assets, stages, metric]); // eslint-disable-line react-hooks/exhaustive-deps
  const laneCount = useMemo(() => {
    const nets = new Set<string>();
    for (const n of nodes) nets.add(str(state.assets.get(n.key)?.msg.data.network) ?? "");
    return nets.size;
  }, [nodes, state.assets]);
  const aspect = quantizeAspect(size.width, size.height);
  const layout = useMemo(() => ({ ...sceneExtents(laneCount), aspect }), [laneCount, aspect]);
  const bounds = useMemo(() => cameraBoundsFor(layout), [layout]);
  const dup = useMemo(() => duplicateNames(state.assets), [state.assets]);

  // Latest values for handlers and tweens (never stale, never dependencies).
  const live = useRef({ api, nodes, bounds, selectedKey, reduced });
  live.current = { api, nodes, bounds, selectedKey, reduced };

  // --- GSAP -----------------------------------------------------------------
  const tweenRef = useRef<gsap.core.Timeline | null>(null);
  const motionRef = useRef(false); // false under prefers-reduced-motion
  const hudRef = useRef<{ assets: (() => void) | null; pulses: (() => void) | null }>({ assets: null, pulses: null });
  const assetsEl = useRef<HTMLElement | null>(null);
  const pulsesEl = useRef<HTMLElement | null>(null);

  const killTween = useCallback((): void => {
    tweenRef.current?.kill();
    tweenRef.current = null;
  }, []);

  // Responsive motion: one matchMedia for the whole view. The camera tweens and
  // the HUD fades are only created in the "no preference" branch.
  const { contextSafe } = useGSAP(
    () => {
      const mm = gsap.matchMedia();
      mm.add({ reduce: "(prefers-reduced-motion: reduce)", ok: "(prefers-reduced-motion: no-preference)" }, (ctx) => {
        const allowed = ctx.conditions?.reduce !== true && !live.current.reduced;
        motionRef.current = allowed;
        if (allowed) {
          // Only opacity is animated on the HUD counters.
          const fade = (el: HTMLElement | null): (() => void) | null => {
            if (!el) return null;
            const to = gsap.quickTo(el, "opacity", { duration: 0.5, ease: "power2.out" });
            return () => {
              gsap.set(el, { opacity: 0.4 });
              to(1);
            };
          };
          hudRef.current = { assets: fade(assetsEl.current), pulses: fade(pulsesEl.current) };
        }
        return () => {
          motionRef.current = false;
          hudRef.current = { assets: null, pulses: null };
          killTween();
        };
      });
      return () => mm.revert();
    },
    { scope: rootRef, dependencies: [reduced], revertOnUpdate: true },
  );

  // Move the camera to `pose`: a short timeline of a plain pose object, or a
  // jump under reduced motion. Every tick goes through api.focus (clamped by
  // camera.ts); a running tween is always killed first.
  const moveCamera = useCallback(
    (pose: Pose, seconds: number, ease: string, from?: Pose): void => {
      const a = live.current.api;
      if (!a) return;
      killTween();
      if (!motionRef.current || !(seconds > 0)) {
        a.focus(pose);
        return;
      }
      const o = toPlain(from ?? a.getPose());
      const to = toPlain(pose);
      if (from) a.focus(from);
      contextSafe(() => {
        const tl = gsap.timeline({
          onUpdate: () => live.current.api?.focus(fromPlain(o)),
          onComplete: () => {
            if (tweenRef.current === tl) tweenRef.current = null;
          },
        });
        tl.to(o, { ...to, duration: seconds, ease });
        tweenRef.current = tl;
      })();
    },
    [contextSafe, killTween],
  );

  const introPlayed = useRef(false);
  useEffect(() => {
    // Entry: start further away along the home direction, ease to home. Once.
    if (!api || !intro || introPlayed.current || !motionRef.current) return;
    introPlayed.current = true;
    const { home, target } = bounds;
    const from: Pose = {
      position: { x: target.x + (home.x - target.x) * INTRO_DISTANCE_FACTOR, y: target.y + (home.y - target.y) * INTRO_DISTANCE_FACTOR, z: target.z + (home.z - target.z) * INTRO_DISTANCE_FACTOR },
      target,
    };
    moveCamera({ position: home, target }, INTRO_SECONDS, "power2.out", from);
  }, [api, intro, bounds, moveCamera]);

  // Camera focus when the selection changes to a node.
  useEffect(() => {
    if (!api || selectedKey === null) return;
    const node = live.current.nodes.find((n) => n.key === selectedKey);
    if (node) moveCamera(focusTarget(node, live.current.bounds), FOCUS_SECONDS, "power2.inOut");
  }, [api, selectedKey, moveCamera]);

  // Counters: a brief fade on change (never the first value).
  const prevCounts = useRef<[number, number] | null>(null);
  useEffect(() => {
    const prev = prevCounts.current;
    prevCounts.current = [nodes.length, pulseStats.active];
    if (!prev) return;
    if (prev[0] !== nodes.length) hudRef.current.assets?.();
    if (prev[1] !== pulseStats.active) hudRef.current.pulses?.();
  }, [nodes.length, pulseStats.active]);

  useEffect(() => () => killTween(), [killTween]);

  // --- Selection --------------------------------------------------------------
  // A selected asset that left the state: tell the parent once.
  const reportedGone = useRef<string | null>(null);
  useEffect(() => {
    if (selectedKey === null || state.assets.has(selectedKey)) {
      reportedGone.current = null;
      return;
    }
    if (reportedGone.current === selectedKey) return;
    reportedGone.current = selectedKey;
    onDeselect?.();
  }, [selectedKey, state.assets, onDeselect]);

  const onHover = useCallback((info: { key: string; x: number; y: number } | null) => setHover(info), []);
  const onStats = useCallback((s: PulseStatsValue) => setPulseStats((p) => (p.merged === s.merged && p.possiblyLost === s.possiblyLost && p.active === s.active ? p : s)), []);

  // Stage size (tooltip clamping).
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const measure = (w: number, h: number): void => {
      if (w > 0 && h > 0) setSize((s) => (Math.round(s.width) === Math.round(w) && Math.round(s.height) === Math.round(h) ? s : { width: w, height: h }));
    };
    const r = el.getBoundingClientRect();
    measure(r.width, r.height);
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const box = entries[0]?.contentRect;
      if (box) measure(box.width, box.height);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // --- Keyboard ---------------------------------------------------------------
  function onKeyDown(e: KeyboardEvent<HTMLElement>): void {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (isTypingTarget(e.target)) return;
    const cur = live.current;
    if (e.key === "Escape") {
      setHover(null);
      setClearHoverToken((t) => t + 1);
      if (cur.selectedKey === null || !onDeselect) return; // nothing to release: let the key propagate
      e.preventDefault();
      stageRef.current?.focus(); // the selection ring goes away: keep focus on the stage
      onDeselect();
    } else if (e.key === "f" || e.key === "F") {
      if (cur.selectedKey === null || !cur.api) return;
      const node = cur.nodes.find((n) => n.key === cur.selectedKey);
      e.preventDefault();
      if (!node) {
        showNotice(OUT_OF_VIEW_NOTICE);
        return;
      }
      cur.api.setUserMoved(true); // a focused pose is the user's choice: it survives a bounds change
      moveCamera(focusTarget(node, cur.bounds), FOCUS_SECONDS, "power2.inOut");
    } else if (e.key === "r" || e.key === "R") {
      if (!cur.api) return;
      e.preventDefault();
      moveCamera({ position: cur.bounds.home, target: cur.bounds.target }, FOCUS_SECONDS, "power2.inOut");
      cur.api.setUserMoved(false); // back to the home pose: the next bounds change re-homes
    } else if (e.key === " " || e.key === "Spacebar") {
      const tag = (e.target as HTMLElement).tagName;
      if (tag === "BUTTON" || tag === "A") return; // Space activates a focused button
      e.preventDefault();
      if (!e.repeat) setUserPaused((p) => !p);
    }
  }

  // User takes the camera: a running tween must not fight the drag/zoom.
  const releaseCamera = useCallback(() => killTween(), [killTween]);

  // --- Texts ------------------------------------------------------------------
  const summary = useMemo(() => {
    const total = state.assets.size;
    if (total === 0) return "Sin assets vigilados";
    let newest = -Infinity;
    const nets = new Set<string>();
    for (const e of state.assets.values()) {
      if (e.ts > newest) newest = e.ts;
      nets.add(str(e.msg.data.network) ?? "");
    }
    const occupied = new Set<string>();
    for (const n of nodes) occupied.add(n.stage);
    return `${total} ${total === 1 ? "asset" : "assets"} en ${nets.size} ${nets.size === 1 ? "red" : "redes"}, ${occupied.size} de ${STAGES.length} etapas con assets, último dato ${ageText(second * 1000 - newest)}`;
    // Recomputed at most once per second.
  }, [second]); // eslint-disable-line react-hooks/exhaustive-deps

  const list = nodes.slice(0, LIST_SIZE);
  const labelOf = (n: Node3D): string => assetLabel(state.assets.get(n.key)?.msg.data ?? {}, dup) ?? displayName(n.key);
  const hoverEntry = hover ? state.assets.get(hover.key) : undefined;
  const tipInfo = useMemo(
    () => (hover && hoverEntry ? nodeTooltipInfo(hoverEntry, stages.get(hover.key), now) : null),
    [hover, hoverEntry, stages, now],
  );
  const selectedEntry = selectedKey === null ? undefined : state.assets.get(selectedKey);
  const selectedName = selectedEntry ? (assetLabel(selectedEntry.msg.data, dup) ?? displayName(selectedKey ?? "")) : null;
  const selectedOutOfView = selectedName !== null && !nodes.some((n) => n.key === selectedKey);

  return (
    <div className="pipeline3d" ref={rootRef} onKeyDown={onKeyDown}>
      <div
        className="pipeline3d__stage"
        ref={stageRef}
        tabIndex={0}
        role="group"
        aria-roledescription="vista tridimensional del pipeline"
        aria-label="Pipeline 3D de assets vigilados"
        aria-describedby={hintId}
        onPointerDown={releaseCamera}
        onWheel={releaseCamera}
        onPointerEnter={() => setPointerIn(true)}
        onPointerLeave={() => setPointerIn(false)}
        onFocus={(e) => {
          if (e.target === e.currentTarget) setStageFocused(true);
        }}
        onBlur={(e) => {
          if (e.target === e.currentTarget) setStageFocused(false);
        }}
      >
        <div className="pipeline3d__canvas">
          <Scene3D label={summary} columnX={layout.columnX} extents={layout.extents} aspect={aspect} reducedMotion={reduced} paused={userPaused} onContextLost={onContextLost} onReady={setApi}>
            <Nodes nodes={nodes} selectedKey={selectedKey} hoveredKey={hover?.key ?? null} onSelect={onSelect} onHover={onHover} reducedMotion={reduced} api={api} intro={intro} clearHoverToken={clearHoverToken} />
            <Pulses state={state} columnX={layout.columnX} api={api} reducedMotion={reduced} paused={userPaused} y={layout.extents.height / 2} labels={controller} onStats={onStats} />
          </Scene3D>
        </div>
        <RejectLabels controller={controller} />
        <NodeTooltip info={tipInfo} x={hover?.x ?? 0} y={hover?.y ?? 0} stage={size} />
        <div className="pipeline3d__hud">
          <p>
            Assets en vista: <b ref={assetsEl}>{nodes.length}</b>
            {" · "}Pulsos activos: <b ref={pulsesEl}>{pulseStats.active}</b>
          </p>
          <PulseStats merged={pulseStats.merged} possiblyLost={pulseStats.possiblyLost} />
          {selectedName !== null ? (
            <p>
              Seleccionado: <bdi className="pipeline3d__name" title={selectedName}>{selectedName}</bdi>
              {selectedOutOfView ? " (fuera de la vista 3D; ver tabla)" : ""}{" "}
              <button
                type="button"
                className="pipeline3d__release"
                onClick={() => {
                  stageRef.current?.focus();
                  onDeselect?.();
                }}
              >
                Soltar
              </button>
            </p>
          ) : null}
        </div>
        <p className="pipeline3d__zoomhint" aria-hidden="true" data-visible={pointerIn && !stageFocused ? "true" : "false"}>
          {ZOOM_HINT_TEXT}
        </p>
        <p className="pipeline3d__paused" role="status">
          {userPaused ? PAUSED_TEXT : notice}
        </p>
      </div>
      <p className="pipeline3d__hint" id={hintId}>
        {HINT_TEXT}
      </p>
      <ul className="pipeline3d__legend" aria-label="Leyenda de la escena">
        <li>Las columnas son las etapas del pipeline, de Fuentes a Ledger.</li>
        <li>La etapa de cada asset se infiere de su última decisión u operación de los últimos 60 s, o de una posición abierta.</li>
        <li>Los pulsos son actividad de todo el pipeline, no de un asset concreto.</li>
        <li>Libro y Estrategia: sin dato por asset.</li>
        <li>No es un mapa de bloques ni de transacciones.</li>
      </ul>
      <p className="pipeline3d__more">
        {hidden > 0 ? `y ${hidden} más. ` : ""}
        <a className="pipeline3d__table-link" href="#assets-table">
          Ver como tabla
        </a>
      </p>
      <ul className="map-list" aria-label="Assets de más liquidez">
        {list.map((n) => (
          <li key={n.key}>
            <button type="button" onClick={() => onSelect(n.key)} aria-pressed={n.key === selectedKey}>
              <bdi className="pipeline3d__name" title={labelOf(n)}>{labelOf(n)}</bdi>, <bdi>{displayName(str(state.assets.get(n.key)?.msg.data.network) ?? "—")}</bdi>, etapa {STAGE_LABELS[n.stage]}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
