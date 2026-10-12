import { Component, lazy, Suspense, useCallback, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import type { Pipeline3DProps } from "../scene3d/Pipeline3D";
import type { Metric } from "../scene3d/placement3d";
import { hasWebGL as detectWebGL } from "../scene3d/webgl";
import { LiveMap, type LiveMapProps } from "./LiveMap";

// The 3D chunk (three.js) is only requested once the 3D tab is rendered.
const Pipeline3D = lazy(() => import("../scene3d/Pipeline3D"));

export const VIEW_KEY = "pe.center.view";
export const METRIC_KEY = "pe.center.metric";

const METRICS: ReadonlyArray<{ value: Metric; label: string }> = [
  { value: "liquidity", label: "Liquidez" },
  { value: "relativePrice", label: "Precio relativo" },
  { value: "age", label: "Antigüedad del dato" },
];

// The entry animation plays only the first time the 3D view mounts in this page session.
let introSeen = false;
export function resetIntroForTests(): void {
  introSeen = false;
}
export const NO_WEBGL_TEXT = "Este navegador no ofrece WebGL: se usa el mapa";
export const CONTEXT_LOST_TEXT = "Se perdió el contexto gráfico: se usa el mapa";

type View = "3d" | "map";
const VIEWS: readonly View[] = ["3d", "map"];
const LABELS: Record<View, string> = { "3d": "Pipeline 3D", map: "Mapa" };

export const LOAD_FAILED_TEXT = "No se pudo cargar la vista 3D: se usa el mapa";

interface BoundaryProps {
  onError: () => void;
  fallback: ReactNode;
  children: ReactNode;
}

// Catches a failed lazy import or a render error in the scene, so the dashboard never goes blank.
class SceneBoundary extends Component<BoundaryProps, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch(error: unknown) {
    console.error("3D view failed", error);
    this.props.onError();
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export interface CenterStageProps extends LiveMapProps {
  hasWebGL?: () => boolean;
}

function readView(): View | null {
  try {
    const v = window.localStorage.getItem(VIEW_KEY);
    return v === "3d" || v === "map" ? v : null;
  } catch {
    return null;
  }
}

function readMetric(): Metric {
  try {
    const v = window.localStorage.getItem(METRIC_KEY);
    return METRICS.some((m) => m.value === v) ? (v as Metric) : "liquidity";
  } catch {
    return "liquidity";
  }
}

function writeMetric(metric: Metric): void {
  try {
    window.localStorage.setItem(METRIC_KEY, metric);
  } catch {
    // Storage blocked: the choice is simply not remembered.
  }
}

// Mounts with the 3D view: decides once whether the entry animation plays and
// marks it as seen after the first commit (state, so a re-render keeps it).
function Stage3D(props: Omit<Pipeline3DProps, "intro">) {
  const [intro] = useState(() => !introSeen);
  useEffect(() => {
    introSeen = true;
  }, []);
  return <Pipeline3D {...props} intro={intro} />;
}

function writeView(view: View): void {
  try {
    window.localStorage.setItem(VIEW_KEY, view);
  } catch {
    // Storage blocked: the choice is simply not remembered.
  }
}

function prefersReducedMotion(): boolean {
  try {
    return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

export function CenterStage({ hasWebGL = detectWebGL, ...mapProps }: CenterStageProps) {
  const uid = useId();
  const [webgl] = useState(() => hasWebGL());
  const [contextLost, setContextLost] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  // An explicit prop wins; otherwise follow the OS setting while mounted.
  const [mediaReduced, setMediaReduced] = useState(prefersReducedMotion);
  const explicitReduced = mapProps.reducedMotion;
  useEffect(() => {
    if (explicitReduced !== undefined || typeof window.matchMedia !== "function") return;
    let mq: MediaQueryList;
    try {
      mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    } catch {
      return;
    }
    const onChange = (): void => setMediaReduced(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [explicitReduced]);
  const reduced = explicitReduced ?? mediaReduced;
  const [choice, setChoice] = useState<View | null>(readView);
  const [metric, setMetric] = useState<Metric>(readMetric);
  const [defaultView] = useState<View>(() => (webgl && !reduced ? "3d" : "map"));
  const refs = useRef<Record<View, HTMLButtonElement | null>>({ "3d": null, map: null });

  const available3d = webgl && !contextLost && !loadFailed;
  const wanted = choice ?? defaultView;
  const view: View = available3d ? wanted : "map";

  const choose = useCallback(
    (next: View, focus = false) => {
      if (next === "3d" && !available3d) return;
      setChoice(next);
      writeView(next);
      if (focus) refs.current[next]?.focus();
    },
    [available3d],
  );

  const onMetric = useCallback((next: Metric) => {
    setMetric(next);
    writeMetric(next);
  }, []);

  const onContextLost = useCallback(() => setContextLost(true), []);
  const onSceneError = useCallback(() => setLoadFailed(true), []);

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const i = VIEWS.indexOf(view);
    let next: View | null = null;
    if (e.key === "ArrowRight") next = VIEWS[(i + 1) % VIEWS.length]!;
    else if (e.key === "ArrowLeft") next = VIEWS[(i + VIEWS.length - 1) % VIEWS.length]!;
    else if (e.key === "Home") next = VIEWS[0]!;
    else if (e.key === "End") next = VIEWS[VIEWS.length - 1]!;
    if (next === null) return;
    e.preventDefault();
    if (next === "3d" && !available3d) return;
    choose(next, true);
  }

  const tabId = (v: View) => `${uid}-tab-${v}`;
  const panelId = `${uid}-panel`;
  const noteId = `${uid}-note`;
  const map = <LiveMap {...mapProps} />;
  const note = !webgl ? NO_WEBGL_TEXT : contextLost ? CONTEXT_LOST_TEXT : loadFailed ? LOAD_FAILED_TEXT : null;

  return (
    <div className="center-stage">
      <div className="center-stage__bar">
      <div className="center-stage__tabs" role="tablist" aria-label="Vista central" onKeyDown={onKeyDown}>
        {VIEWS.map((v) => {
          const disabled = v === "3d" && !available3d;
          return (
            <button
              key={v}
              type="button"
              role="tab"
              id={tabId(v)}
              ref={(el) => {
                refs.current[v] = el;
              }}
              aria-selected={view === v}
              aria-controls={panelId}
              aria-disabled={disabled ? true : undefined}
              aria-describedby={disabled && note !== null ? noteId : undefined}
              tabIndex={view === v ? 0 : -1}
              className="center-stage__tab"
              onClick={() => choose(v)}
            >
              {LABELS[v]}
            </button>
          );
        })}
      </div>
        {view === "3d" ? (
          <label className="center-stage__metric">
            <span>Eje vertical</span>
            <select value={metric} onChange={(e) => onMetric(e.target.value as Metric)}>
              {METRICS.map((m) => (
                <option key={m.value} value={m.value}>
                  {m.label}
                </option>
              ))}
            </select>
          </label>
        ) : null}
      </div>
      {note !== null ? (
        <p className="center-stage__note" id={noteId} role={webgl ? "status" : undefined}>
          {note}
        </p>
      ) : null}
      <div role="tabpanel" id={panelId} aria-labelledby={tabId(view)} className="center-stage__panel">
        {view === "3d" ? (
          <SceneBoundary onError={onSceneError} fallback={map}>
            <Suspense fallback={map}>
              <Stage3D {...mapProps} reducedMotion={reduced} metric={metric} onContextLost={onContextLost} />
            </Suspense>
          </SceneBoundary>
        ) : (
          map
        )}
      </div>
    </div>
  );
}
