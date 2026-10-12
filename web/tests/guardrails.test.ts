// Static guardrails over the shipped frontend sources (test files excluded).
import { describe, expect, it } from "vitest";

const modules = import.meta.glob("../src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const files = Object.entries(modules)
  .filter(([path]) => !/\.test\.tsx?$/.test(path))
  .map(([path, text]) => ({ path: path.replace("../", "web/"), text }));

function hits(re: RegExp, allow: (path: string) => boolean = () => false): string[] {
  const out: string[] = [];
  for (const f of files) {
    if (allow(f.path)) continue;
    f.text.split("\n").forEach((raw, i) => {
      const line = raw.replace(/(^|[^:])\/\/.*$/, "$1"); // drop line comments (but keep "http://")
      if (re.test(line)) out.push(`${f.path}:${i + 1}: ${raw.trim()}`);
    });
  }
  return out;
}

describe("frontend guardrails", () => {
  it("scans a plausible set of sources", () => {
    expect(files.length).toBeGreaterThan(20);
    expect(files.some((f) => f.path === "web/src/App.tsx")).toBe(true);
    expect(files.some((f) => /\.test\./.test(f.path))).toBe(false);
  });

  it("is read-only: no socket send, no non-GET request, no beacon or XHR", () => {
    expect(hits(/\.send\s*\(/)).toEqual([]);
    expect(hits(/\[\s*["'`]send["'`]\s*\]\s*\(/)).toEqual([]); // ws["send"](...)
    expect(hits(/[{,]\s*method\s*[,}]/)).toEqual([]); // fetch(url, { method }) shorthand
    expect(hits(/\bsendBeacon\b|XMLHttpRequest/)).toEqual([]);
    const methods = hits(/\bmethod\s*:/).filter((h) => !/method\s*:\s*["']GET["']/i.test(h));
    expect(methods).toEqual([]);
  });

  it("never converts money to a JS number outside the whitelist", () => {
    // Whitelist: EquityCurve.plotValue (pixel position only, never displayed).
    // map/layout.radiusFromLiquidity reads digits without Number(), so it needs no entry.
    const allow = (p: string) => p === "web/src/components/EquityCurve.tsx";
    expect(hits(/\bNumber\s*\(|Number\.parse/, allow)).toEqual([]);
    // parseFloat/parseInt have no whitelist at all, not even in EquityCurve.
    expect(hits(/\bparseFloat\s*\(|\bparseInt\s*\(/)).toEqual([]);
    // Other ways to turn text into a number: arithmetic identity coercions, ~~ and rounding of money-like values.
    expect(hits(/[A-Za-z_)\]]\s*\*\s*1(?![.\d])|[A-Za-z_)\]]\s*-\s*0(?![.\d])|~~\s*[A-Za-z_(]/, allow)).toEqual([]);
    expect(
      hits(/Math\.(round|floor|ceil|trunc)\(\s*(str\(|[\w.]*(price|cash|reserved|liquidity|fdv|quantity|cost|pnl|fee|usd|amount)\w*)/i, allow),
    ).toEqual([]);
    expect(hits(/(^|[=(,:?&|]\s*)\+\s*[A-Za-z_(]/, allow)).toEqual([]);
    const curve = files.find((f) => f.path === "web/src/components/EquityCurve.tsx")!;
    expect(curve.text).not.toMatch(/parseFloat|parseInt/);
    expect(curve.text.split("\n").filter((l) => /\bNumber\s*\(/.test(l))).toHaveLength(1);
    expect(curve.text).toMatch(/function plotValue[\s\S]{0,200}Number\(/);
    expect(hits(/(^|[=(,:?&|]\s*)\+\s*[A-Za-z_(]/)).toEqual([]);
  });

  it("has no dynamic code execution or raw HTML injection", () => {
    expect(hits(/\beval\s*\(|new\s+Function\b|dangerouslySetInnerHTML|innerHTML\s*=/)).toEqual([]);
  });

  it("references no absolute http(s) URL", () => {
    expect(hits(/https?:\/\//)).toEqual([]);
  });
});
