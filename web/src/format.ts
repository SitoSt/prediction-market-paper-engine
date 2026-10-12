// String-based formatting for money and quantities. Recorded decimals are never
// converted to JS numbers: they are parsed, shifted and grouped as text.
// Output uses Spanish conventions: space-grouped thousands, decimal comma,
// typographic minus.

const DASH = "—";
const MINUS = "−";
const MAX_EXPONENT = 400;
const DECIMAL_RE = /^([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/;

interface Parsed {
  neg: boolean;
  int: string; // no leading zeros, "0" when empty
  frac: string; // recorded fractional digits, as expanded
}

function digitsToInt(s: string): number {
  let n = 0;
  for (let i = 0; i < s.length; i++) n = n * 10 + (s.charCodeAt(i) - 48);
  return n;
}

// Parses plain or scientific decimal text; returns null when invalid.
function parseDecimal(text: string | null | undefined): Parsed | null {
  if (typeof text !== "string") return null;
  const m = DECIMAL_RE.exec(text.trim());
  if (!m) return null;
  const [, signText, intPart, fracPart = "", expText] = m;
  if (intPart === "" && fracPart === "") return null;
  let exp = 0;
  if (expText !== undefined) {
    const expDigits = expText.replace(/^[+-]/, "");
    if (expDigits.length > 4) return null;
    exp = digitsToInt(expDigits);
    if (exp > MAX_EXPONENT) return null;
    if (expText.startsWith("-")) exp = -exp;
  }
  const digits = intPart + fracPart;
  const point = intPart.length + exp;
  let int: string;
  let frac: string;
  if (point <= 0) {
    int = "";
    frac = "0".repeat(-point) + digits;
  } else if (point >= digits.length) {
    int = digits + "0".repeat(point - digits.length);
    frac = "";
  } else {
    int = digits.slice(0, point);
    frac = digits.slice(point);
  }
  int = int.replace(/^0+/, "") || "0";
  return { neg: signText === "-", int, frac };
}

function group(int: string): string {
  return int.replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

interface FormatOptions {
  sign?: boolean;
  decimals?: number;
}

function formatParsed(p: Parsed, decimals: number, opts: { sign?: boolean; trim?: boolean }): string {
  let keep = decimals;
  // Small amounts: if the integer part is 0 and significant digits sit beyond
  // the default decimals, keep up to 8 so the value does not collapse to zero.
  if (p.int === "0" && /[1-9]/.test(p.frac.slice(decimals))) keep = Math.max(decimals, 8);
  let frac = p.frac.slice(0, keep);
  if (opts.trim) frac = frac.replace(/0+$/, "");
  else if (keep > decimals) frac = frac.replace(/0+$/, "").padEnd(decimals, "0");
  const zero = p.int === "0" && /^0*$/.test(frac);
  const sign = zero ? "" : p.neg ? MINUS : opts.sign ? "+" : "";
  return sign + group(p.int) + (frac ? "," + frac : "");
}

export function money(text: string | null | undefined, opts: FormatOptions = {}): string {
  const p = parseDecimal(text);
  if (!p) return DASH;
  return formatParsed(p, opts.decimals ?? 2, { sign: opts.sign });
}

// Unit prices. Unlike money(), a non-zero value is never shown as zero: below 1
// it keeps four significant digits after the leading zeros, and when the value
// is tiny (more than PLAIN_ZEROS leading zeros) it switches to scientific text
// with a decimal comma ("8,49e-15"). At 1 or more it shows two decimals from
// 100 up and up to four (at least two) below that. Text only, no Number().
const PLAIN_ZEROS = 8;

export function price(text: string | null | undefined): string {
  const p = parseDecimal(text);
  if (!p) return DASH;
  const sign = p.neg && /[1-9]/.test(p.int + p.frac) ? MINUS : "";
  if (p.int !== "0") {
    if (p.int.length >= 3) return sign + group(p.int) + "," + p.frac.padEnd(2, "0").slice(0, 2);
    const frac = p.frac.slice(0, 4).replace(/0+$/, "").padEnd(2, "0");
    return sign + group(p.int) + "," + frac;
  }
  const lead = p.frac.search(/[1-9]/);
  if (lead < 0) return "0,00";
  if (lead > PLAIN_ZEROS) {
    const sig = p.frac.slice(lead, lead + 4).replace(/0+$/, "");
    const mantissa = sig.length > 1 ? sig[0] + "," + sig.slice(1) : sig;
    return `${sign}${mantissa}e-${lead + 1}`;
  }
  const frac = p.frac.slice(0, lead + 4).replace(/0+$/, "").padEnd(2, "0");
  return sign + "0," + frac;
}

// Up to 8 decimals, trailing zeros trimmed.
export function quantity(text: string | null | undefined, opts: { sign?: boolean } = {}): string {
  const p = parseDecimal(text);
  if (!p) return DASH;
  return formatParsed(p, 8, { sign: opts.sign, trim: true });
}

// Input is already a percent value ("12.5" means 12,5 %), not a ratio.
export function percentText(text: string | null | undefined, opts: FormatOptions = {}): string {
  const p = parseDecimal(text);
  if (!p) return DASH;
  return formatParsed(p, opts.decimals ?? 2, { sign: opts.sign, trim: true }) + " %";
}

// Age in milliseconds (a duration, not money, so Math is fine here).
export function ageText(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "sin dato";
  const total = Math.max(0, Math.floor(ms / 1000));
  if (total < 60) return `hace ${total} s`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `hace ${minutes} min`;
  return `hace ${Math.floor(minutes / 60)} h`;
}

// HH:MM:SS in the viewer's local time.
export function clockTime(iso: string | null | undefined): string {
  if (!iso) return DASH;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return DASH;
  const two = (n: number) => String(n).padStart(2, "0");
  return `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`;
}

// --- Exact decimal arithmetic on text, via BigInt scaled integers ---

function scaled(p: Parsed, fracLen: number): bigint {
  const v = BigInt(p.int + p.frac.padEnd(fracLen, "0"));
  return p.neg ? -v : v;
}

// Exact sum of two decimal strings ("0.1" + "0.2" = "0.3"). Returns null when
// either input is invalid. The result is plain notation with trailing zeros trimmed.
export function addDecimalText(a: string, b: string): string | null {
  const pa = parseDecimal(a);
  const pb = parseDecimal(b);
  if (!pa || !pb) return null;
  const len = Math.max(pa.frac.length, pb.frac.length);
  const sum = scaled(pa, len) + scaled(pb, len);
  const neg = sum < BigInt(0);
  const digits = (neg ? -sum : sum).toString().padStart(len + 1, "0");
  const int = digits.slice(0, digits.length - len);
  const frac = digits.slice(digits.length - len).replace(/0+$/, "");
  const body = frac ? `${int}.${frac}` : int;
  return neg ? `-${body}` : body;
}

// Numeric comparison of decimal strings: negative, 0 or positive like a sort
// comparator. null, undefined and invalid text count as "missing" and are
// greater than any value (equal to each other), so an ascending sort puts
// missing last for free. Callers that sort descending handle missing themselves.
export function compareDecimalText(
  a: string | null | undefined,
  b: string | null | undefined,
): number {
  const pa = parseDecimal(a);
  const pb = parseDecimal(b);
  if (!pa || !pb) return pa ? -1 : pb ? 1 : 0;
  const len = Math.max(pa.frac.length, pb.frac.length);
  const x = scaled(pa, len);
  const y = scaled(pb, len);
  return x < y ? -1 : x > y ? 1 : 0;
}

// Sort keys for a batch of decimal strings, parsed once: every valid value is
// scaled to the batch's longest fraction so plain bigint comparison gives the
// same order as compareDecimalText. Invalid or missing values give null.
export function decimalSortKeys(values: ReadonlyArray<string | null | undefined>): Array<bigint | null> {
  const parsed = values.map((v) => parseDecimal(v));
  let len = 0;
  for (const p of parsed) if (p && p.frac.length > len) len = p.frac.length;
  return parsed.map((p) => (p ? scaled(p, len) : null));
}

// Untrusted names (pool names come from public APIs) are shown without Unicode
// bidirectional control characters, which can reorder the text around them.
const BIDI_RE = /[\u202A-\u202E\u2066-\u2069\u200E\u200F\u061C]/g;

export function displayName(text: string): string {
  return text.replace(BIDI_RE, "");
}
