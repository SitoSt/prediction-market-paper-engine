import { useCallback, type CSSProperties, useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { ageText, displayName, money, price } from "../format";
import { assetLabel, duplicateNames, messageAge } from "../derive";
import { buildTheme, draw, type DrawScene } from "../map/draw";
import { createLayoutMemo, layoutNodes, type Layout } from "../map/layout";
import { FLASH_MS, hitTest, INTRO_TOTAL_MS, sceneModel, tooltipPosition, type SceneItem, type SceneOptions } from "../map/scene";
import type { Entry, FeedState } from "../store";

export const MAP_CAPTION = "Mapa de los pools vigilados; no muestra bloques ni transacciones";
const LIST_SIZE = 20;
const DEFAULT_SIZE = { width: 800, height: 480 };
const NO_FLASHES: ReadonlyMap<string, number> = new Map();

export interface LiveMapProps {
  state: FeedState;
  now: number; // wall time, epoch ms (data age)
  selectedKey: string | null;
  onSelect: (key: string) => void;
  onDeselect?: () => void; // close button / Escape on the selection card
  reducedMotion?: boolean;
  clock?: () => number; // animation clock, injected by tests
}

function str(v: unknown): string | null {
  return typeof v === "string" && v !== "" ? v : null;
}

function prefersReducedMotion(): boolean {
  try {
    return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function defaultClock(): number {
  return performance.now();
}

function statusText(it: SceneItem | undefined, ageMs: number | null): string {
  if (!it) return "";
  const parts = [it.stale ? "▲ sin novedades" : "● al día"];
  if (it.position) parts.push("posición abierta");
  if (it.rejection !== null) parts.push(`rechazo reciente: ${it.rejection}`);
  return `${parts.join(", ")}, ${ageText(ageMs)}`;
}

interface CardProps {
  entry: Entry | undefined;
  item: SceneItem | undefined;
  now: number;
  className: string;
  id?: string;
  style?: CSSProperties;
  onClose?: () => void;
  dup: ReadonlySet<string>;
}

function AssetCard({ entry, item, now, className, id, style, onClose, dup }: CardProps) {
  if (!entry) return null;
  const d = entry.msg.data;
  const label = assetLabel(d, dup);
  return (
    <div className={className} id={id} style={style}>
      <strong>{label === null ? "—" : <bdi>{label}</bdi>}</strong>
      {onClose ? (
        <button type="button" className="map-card__close" onClick={onClose} aria-label="Cerrar detalle">
          ×
        </button>
      ) : null}
      <dl>
        <div><dt>Red</dt><dd>{str(d.network) ?? "—"}</dd></div>
        <div><dt>Precio (USD)</dt><dd>{price(str(d.price_usd))}</dd></div>
        <div><dt>Liquidez (USD)</dt><dd>{money(str(d.liquidity_usd))}</dd></div>
      </dl>
      <p>{statusText(item, messageAge(entry.msg, now))}</p>
    </div>
  );
}

export function LiveMap({ state, now, selectedKey, onSelect, onDeselect, reducedMotion, clock = defaultClock }: LiveMapProps) {
  const [mediaReduced, setMediaReduced] = useState(prefersReducedMotion);
  const reduced = reducedMotion ?? mediaReduced;
  // Follow the OS setting while the page is open (only when not forced by a prop).
  useEffect(() => {
    if (reducedMotion !== undefined || typeof window.matchMedia !== "function") return;
    let mq: MediaQueryList;
    try {
      mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    } catch {
      return;
    }
    const onChange = () => setMediaReduced(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [reducedMotion]);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [size, setSize] = useState(DEFAULT_SIZE);
  const [hoverKey, setHoverKey] = useState<string | null>(null);
  const [tipPos, setTipPos] = useState({ x: 0, y: 0 });

  // Layout depends on (key, network, liquidity text, size) only: a price tick
  // returns the same object, so nothing downstream is rebuilt.
  const [layoutMemo] = useState(() => createLayoutMemo(layoutNodes));
  const layout: Layout = useMemo(() => layoutMemo(state.assets, size), [layoutMemo, state.assets, size]);

  // Everything the animation loop reads lives in refs, so the loop never
  // depends on React renders.
  const live = useRef({ state, layout, now, selectedKey, hoverKey, reduced, size });
  live.current = { state, layout, now, selectedKey, hoverKey, reduced, size };
  const flashes = useRef(new Map<string, number>());
  const seenTs = useRef(new Map<string, number>());
  const rejected = useRef(new Set<string>());
  const introStart = useRef<number | null>(null);
  const introDone = useRef(false);
  const pointer = useRef<{ x: number; y: number } | null>(null);
  const items = useRef<SceneItem[]>([]);
  const raf = useRef<number | null>(null);
  const ctxRef = useRef<CanvasRenderingContext2D | null>(null);
  const sceneRef = useRef<DrawScene | null>(null);
  const frameFn = useRef<() => void>(() => {});

  const schedule = useCallback(() => {
    if (raf.current !== null || document.hidden) return;
    raf.current = window.requestAnimationFrame(() => frameFn.current());
  }, []);

  frameFn.current = () => {
    raf.current = null;
    if (document.hidden) return;
    const cur = live.current;
    const t = clock();
    if (introStart.current === null && !introDone.current && cur.layout.nodes.length > 0) {
      introStart.current = cur.reduced ? null : t;
      if (cur.reduced) introDone.current = true;
    }
    const opts: SceneOptions = { clock: t, reducedMotion: cur.reduced, introStart: introStart.current };
    const scene = sceneModel(cur.state, cur.layout, cur.now, flashes.current, opts);
    items.current = scene;

    // New rejections pulse once, like a new price.
    let animating = false;
    const nowRejected = new Set<string>();
    for (const it of scene) {
      if (it.rejection === null) continue;
      nowRejected.add(it.key);
      if (!rejected.current.has(it.key)) {
        flashes.current.set(it.key, t);
        animating = true;
      }
    }
    rejected.current = nowRejected;

    if (pointer.current) {
      const hit = hitTest(scene, pointer.current.x, pointer.current.y);
      if (hit !== cur.hoverKey) {
        setHoverKey(hit);
        setTipPos(tooltipPosition(pointer.current.x, pointer.current.y, cur.size.width, cur.size.height));
      }
    }

    const ctx = ctxRef.current;
    const sc = sceneRef.current;
    if (ctx && sc) {
      sc.items = scene;
      sc.selectedKey = cur.selectedKey;
      sc.hoverKey = cur.hoverKey;
      draw(ctx, sc);
    }

    for (const [key, start] of flashes.current) {
      if (t - start >= FLASH_MS) flashes.current.delete(key);
      else animating = true;
    }
    if (introStart.current !== null) {
      if (t - introStart.current < INTRO_TOTAL_MS) animating = true;
      else {
        introStart.current = null;
        introDone.current = true;
      }
    }
    if (animating) schedule();
  };

  // Canvas size and pixel ratio; theme (gradients) rebuilt per layout.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    // Assigning width/height clears the backing store: only when they change.
    const pw = Math.round(size.width * dpr);
    const ph = Math.round(size.height * dpr);
    if (canvas.width !== pw) canvas.width = pw;
    if (canvas.height !== ph) canvas.height = ph;
    const ctx = canvas.getContext("2d");
    ctxRef.current = ctx;
    sceneRef.current = ctx
      ? {
          width: size.width,
          height: size.height,
          dpr,
          islands: layout.islands,
          items: [],
          selectedKey: null,
          hoverKey: null,
          moreText: layout.hidden > 0 ? `y ${layout.hidden} más` : null,
          theme: buildTheme(ctx, layout.islands),
        }
      : null;
    schedule();
  }, [layout, size, schedule]);

  // New price = the asset's message ts went up since last render, or the pool
  // appeared after the first paint. A snapshot that renumbers unchanged data
  // (same ts) does not flash; neither does first sight.
  useEffect(() => {
    const t = clock();
    const prev = seenTs.current;
    const next = new Map<string, number>();
    for (const [key, e] of state.assets) {
      next.set(key, e.ts);
      const before = prev.get(key);
      if ((before !== undefined && e.ts > before) || (before === undefined && prev.size > 0)) flashes.current.set(key, t);
    }
    seenTs.current = next;
    schedule();
  }, [state.assets, clock, schedule]);

  // Anything else the picture depends on.
  useEffect(() => {
    schedule();
  }, [now, selectedKey, hoverKey, reduced, state.decisions, state.positions, schedule]);

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const measure = (w: number, h: number) => {
      if (w > 0 && h > 0) setSize((s) => (Math.round(s.width) === Math.round(w) && Math.round(s.height) === Math.round(h) ? s : { width: w, height: h }));
    };
    const r = stage.getBoundingClientRect();
    measure(r.width, r.height);
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver((entries) => {
        const box = entries[0]?.contentRect;
        if (box) measure(box.width, box.height);
      });
      ro.observe(stage);
    }
    const onVisibility = () => {
      if (!document.hidden) schedule();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      ro?.disconnect();
      document.removeEventListener("visibilitychange", onVisibility);
      if (raf.current !== null) {
        window.cancelAnimationFrame(raf.current);
        raf.current = null;
      }
    };
  }, [schedule]);

  function toLocal(e: { clientX: number; clientY: number }): { x: number; y: number } {
    const r = canvasRef.current?.getBoundingClientRect();
    return { x: e.clientX - (r?.left ?? 0), y: e.clientY - (r?.top ?? 0) };
  }

  function onPointerMove(e: ReactPointerEvent<HTMLCanvasElement>) {
    // Cheap: store the position; the animation frame does the nearest search.
    pointer.current = toLocal(e);
    schedule();
  }

  function onPointerLeave() {
    pointer.current = null;
    setHoverKey(null);
  }

  function onClick(e: ReactPointerEvent<HTMLCanvasElement> | React.MouseEvent<HTMLCanvasElement>) {
    const p = toLocal(e);
    const cur = live.current;
    const scene = items.current.length > 0 ? items.current : sceneModel(cur.state, cur.layout, cur.now, NO_FLASHES, { clock: 0, reducedMotion: true, introStart: null });
    const hit = hitTest(scene, p.x, p.y);
    if (hit !== null) onSelect(hit);
  }

  function closeCard() {
    stageRef.current?.focus();
    onDeselect?.();
  }

  function onKeyDown(e: KeyboardEvent<HTMLElement>) {
    if (e.key === "Escape") {
      pointer.current = null;
      setHoverKey(null);
      if (selectedKey !== null) {
        stageRef.current?.focus(); // the card is about to unmount: keep focus on the map
        onDeselect?.();
      }
    }
  }

  // aria-label: recomputed at most once per second (now ticks per second).
  const second = Math.floor(now / 1000);
  const summary = useMemo(() => {
    const total = state.assets.size;
    if (total === 0) return "Sin assets vigilados";
    let newest = -Infinity;
    const networks = new Set<string>();
    for (const e of state.assets.values()) {
      if (e.ts > newest) newest = e.ts;
      networks.add(str(e.msg.data.network) ?? "");
    }
    return `${total} assets en ${networks.size} redes, último dato ${ageText(second * 1000 - newest)}`;
  }, [state.assets, second]);

  const dup = useMemo(() => duplicateNames(state.assets), [state.assets]);
  const list = layout.nodes.slice(0, LIST_SIZE);
  // Items for the cards (status text); only built while a card is shown.
  const cardScene = useMemo(
    () =>
      hoverKey === null && selectedKey === null
        ? []
        : sceneModel(state, layout, now, NO_FLASHES, { clock: 0, reducedMotion: true, introStart: null }),
    [state, layout, now, hoverKey, selectedKey],
  );
  const itemByKey = (key: string | null) => (key === null ? undefined : cardScene.find((i) => i.key === key));
  const hovered = hoverKey === null ? undefined : state.assets.get(hoverKey);
  const selected = selectedKey === null ? undefined : state.assets.get(selectedKey);

  return (
    <div className="live-map" onKeyDown={onKeyDown}>
      <div className="live-map__stage" ref={stageRef} tabIndex={-1}>
        <canvas
          ref={canvasRef}
          className="live-map__canvas"
          role="img"
          aria-label={summary}
          title={MAP_CAPTION}
          onPointerMove={onPointerMove}
          onPointerLeave={onPointerLeave}
          onClick={onClick}
        />
        {hovered ? (
          <AssetCard
            entry={hovered}
            dup={dup}
            item={itemByKey(hoverKey)}
            now={now}
            className="map-tip"
            id="map-tooltip"
            style={{ left: Math.round(tipPos.x), top: Math.round(tipPos.y) }}
          />
        ) : null}
        {selected ? (
          <AssetCard
            entry={selected}
            dup={dup}
            item={itemByKey(selectedKey)}
            now={now}
            className="map-card"
            onClose={closeCard}
          />
        ) : null}
      </div>
      <p className="live-map__caption">
        {MAP_CAPTION}
        {layout.hidden > 0 ? ` (y ${layout.hidden} más)` : ""}.{" "}
        <a className="map-skip" href="#assets-table">Ver como tabla</a>
      </p>
      <ul className="map-list" aria-label="Assets de más liquidez">
        {list.map((n) => (
          <li key={n.key}>
            <button type="button" onClick={() => onSelect(n.key)} aria-pressed={n.key === selectedKey}>
              <bdi>{assetLabel(state.assets.get(n.key)?.msg.data ?? {}, dup) ?? displayName(n.key)}</bdi>, {n.network}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
