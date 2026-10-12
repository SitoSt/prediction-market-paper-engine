// Test helper (not imported by the app).
// Recording fake of the 2D context: counts calls, keeps the arguments of each
// call, and snapshots the style state at every fill/stroke.
export interface PaintEvent {
  op: "fill" | "stroke";
  style: unknown;
  alpha: unknown;
  dash: number[];
  lineWidth: unknown;
  arc: number[] | null; // x, y, radius of the last arc
}

export function fakeContext() {
  const calls: Record<string, number> = {};
  const args: Record<string, unknown[][]> = {};
  const log: string[] = [];
  const events: PaintEvent[] = [];
  const target: Record<string, unknown> = {};
  let dash: number[] = [];
  let arc: number[] | null = null;
  const ctx = new Proxy(target, {
    get(t, prop: string) {
      if (prop in t) return t[prop];
      return (...a: unknown[]) => {
        calls[prop] = (calls[prop] ?? 0) + 1;
        (args[prop] ??= []).push(a);
        log.push(prop);
        if (prop === "setLineDash") dash = [...(a[0] as number[])];
        if (prop === "arc") arc = [a[0] as number, a[1] as number, a[2] as number];
        if (prop === "fill" || prop === "stroke") {
          events.push({
            op: prop,
            style: prop === "fill" ? t.fillStyle : t.strokeStyle,
            alpha: t.globalAlpha,
            dash: [...dash],
            lineWidth: t.lineWidth,
            arc: arc ? [...arc] : null,
          });
        }
        if (prop === "createRadialGradient") return { addColorStop: () => {} };
        return a[0];
      };
    },
    set(t, prop: string, value) {
      t[prop] = value;
      return true;
    },
  }) as unknown as CanvasRenderingContext2D;
  return { ctx, calls, args, log, events };
}
