import { describe, expect, it } from "vitest";
import {
  addDecimalText,
  ageText,
  clockTime,
  displayName,
  compareDecimalText,
  money,
  percentText,
  price,
  quantity,
} from "./format";

describe("money", () => {
  it("keeps the recorded digits and groups thousands", () => {
    expect(money("1234567.8900")).toBe("1 234 567,89");
    expect(money("0.05")).toBe("0,05");
  });
  it("handles scientific notation without Number()", () => {
    expect(money("1E-7")).toBe("0,0000001");
    expect(money("2.5E+3")).toBe("2 500");
  });
  it("shows a dash for missing or invalid values", () => {
    expect(money(null)).toBe("—");
    expect(money("abc")).toBe("—");
    expect(money(undefined)).toBe("—");
    expect(money("")).toBe("—");
    expect(money("1e99999")).toBe("—");
  });
  it("prefixes the sign for signed amounts", () => {
    expect(money("-12.30", { sign: true })).toBe("−12,30");
    expect(money("12.30", { sign: true })).toBe("+12,30");
  });
  it("shows a minus for negatives even without the sign option", () => {
    expect(money("-1234.5")).toBe("−1 234,5");
  });
  it("never signs zero", () => {
    expect(money("0", { sign: true })).toBe("0");
    expect(money("-0.0", { sign: true })).toBe("0,0");
  });
  it("respects decimals and truncates instead of rounding", () => {
    expect(money("12.999", { decimals: 2 })).toBe("12,99");
    expect(money("12.5", { decimals: 0 })).toBe("12");
  });
  it("accepts leading plus and bare fractions", () => {
    expect(money("+3.5")).toBe("3,5");
    expect(money(".5")).toBe("0,5");
  });
});

describe("quantity", () => {
  it("keeps up to 8 decimals and trims trailing zeros", () => {
    expect(quantity("1.50000000")).toBe("1,5");
    expect(quantity("0.123456789")).toBe("0,12345678");
    expect(quantity("1000")).toBe("1 000");
    expect(quantity("1E-8")).toBe("0,00000001");
  });
  it("shows a dash for missing values", () => {
    expect(quantity(null)).toBe("—");
    expect(quantity("x")).toBe("—");
  });
});

describe("percentText", () => {
  it("formats a percent-valued decimal text", () => {
    expect(percentText("12.5")).toBe("12,5 %");
    expect(percentText("-0.25")).toBe("−0,25 %");
    expect(percentText(null)).toBe("—");
  });
});

describe("ageText", () => {
  it("speaks plain Spanish", () => {
    expect(ageText(4_000)).toBe("hace 4 s");
    expect(ageText(125_000)).toBe("hace 2 min");
    expect(ageText(7_300_000)).toBe("hace 2 h");
    expect(ageText(null)).toBe("sin dato");
  });
  it("treats negative skew as just now", () => {
    expect(ageText(-500)).toBe("hace 0 s");
  });
});

describe("clockTime", () => {
  it("formats HH:MM:SS in local time", () => {
    expect(clockTime("2026-10-12T10:05:09Z")).toMatch(/^\d{2}:\d{2}:\d{2}$/);
  });
  it("shows a dash for missing or invalid timestamps", () => {
    expect(clockTime(null)).toBe("—");
    expect(clockTime("nope")).toBe("—");
  });
});

describe("addDecimalText", () => {
  it("adds without float error", () => {
    expect(addDecimalText("0.1", "0.2")).toBe("0.3");
    expect(addDecimalText("1E-7", "1")).toBe("1.0000001");
  });
  it("handles negatives and cancellation", () => {
    expect(addDecimalText("-5", "3")).toBe("-2");
    expect(addDecimalText("5", "-3.5")).toBe("1.5");
    expect(addDecimalText("-1.5", "-2.25")).toBe("-3.75");
    expect(addDecimalText("1.5", "-1.5")).toBe("0");
  });
  it("handles scientific notation and big values exactly", () => {
    expect(addDecimalText("2.5E+3", "0.5")).toBe("2500.5");
    expect(addDecimalText("123456789012345678.1", "0.9")).toBe("123456789012345679");
  });
  it("returns null for invalid input", () => {
    expect(addDecimalText("abc", "1")).toBeNull();
    expect(addDecimalText("1", "")).toBeNull();
  });
});

describe("compareDecimalText", () => {
  // Convention: null/undefined/invalid is "missing" and is greater than any
  // value, so ascending sorts put missing last. Callers reverse for descending.
  it("orders numerically, not lexically", () => {
    expect(compareDecimalText("9", "10")).toBeLessThan(0);
    expect(compareDecimalText("10", "9")).toBeGreaterThan(0);
    expect(compareDecimalText("0.10", "0.1")).toBe(0);
    expect(compareDecimalText("1E-7", "0.0000002")).toBeLessThan(0);
  });
  it("orders negatives", () => {
    expect(compareDecimalText("-2", "-1")).toBeLessThan(0);
    expect(compareDecimalText("-1", "1")).toBeLessThan(0);
    expect(compareDecimalText("-0", "0")).toBe(0);
  });
  it("sorts missing values after any value", () => {
    expect(compareDecimalText(null, "5")).toBeGreaterThan(0);
    expect(compareDecimalText("5", undefined)).toBeLessThan(0);
    expect(compareDecimalText(null, undefined)).toBe(0);
    expect(compareDecimalText("abc", "5")).toBeGreaterThan(0);
    expect(["3", null, "-1", "2"].sort(compareDecimalText)).toEqual(["-1", "2", "3", null]);
  });
});

describe("price", () => {
  it("never prints zero for the real tiny prices", () => {
    expect(price("5.907e-8")).toBe("0,00000005907");
    expect(price("0.0000000590700")).toBe("0,00000005907");
    expect(price("8.49e-15")).toBe("8,49e-15");
    expect(price("6.57e-21")).toBe("6,57e-21");
  });
  it("shows exact zero as 0,00 and missing as a dash", () => {
    expect(price("0")).toBe("0,00");
    expect(price("0.0000")).toBe("0,00");
    expect(price("-0")).toBe("0,00");
    expect(price(null)).toBe("—");
    expect(price("abc")).toBe("—");
  });
  it("keeps the sign of negatives", () => {
    expect(price("-0.000123456")).toBe("−0,0001234");
    expect(price("-1.5")).toBe("−1,50");
  });
  it("behaves like money for values of one or more", () => {
    expect(price("1234.5678")).toBe("1 234,56");
    expect(price("12.3456789")).toBe("12,3456");
    expect(price("2")).toBe("2,00");
    expect(price("1.5E+3")).toBe("1 500,00");
  });
  it("keeps four significant digits below one", () => {
    expect(price("0.05")).toBe("0,05");
    expect(price("0.123456")).toBe("0,1234");
  });
});

describe("displayName", () => {
  it("strips Unicode bidi controls and keeps ordinary text", () => {
    expect(displayName("\u202EtreM / SOL")).toBe("treM / SOL");
    expect(displayName("a\u2066b\u2069c\u200Ed\u200Fe\u061Cf\u202A\u202B\u202C\u202D")).toBe("abcdef");
    expect(displayName("Pepe / SOL")).toBe("Pepe / SOL");
  });
});
