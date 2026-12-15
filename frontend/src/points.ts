/** Point amounts are decimal strings. Formatting must never change submission data. */
export type PointValue = string | number | null | undefined;
type Decimal = { units: bigint; scale: number };
type Rounding = "half-up" | "ceil" | "floor";

function decimal(value: PointValue): Decimal | null {
  if (value == null || typeof value === "number" && !Number.isFinite(value)) return null;
  const text = String(value).trim();
  if (text.length > 128) return null;
  const match = /^([+-]?)(\d+)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(text);
  if (!match) return null;
  const exponent = Number(match[4] || 0);
  if (!Number.isSafeInteger(exponent) || Math.abs(exponent) > 100) return null;
  const scale = (match[3]?.length || 0) - exponent;
  let units = BigInt(match[2] + (match[3] || "")) * (match[1] === "-" ? -1n : 1n);
  if (scale < 0) units *= 10n ** BigInt(-scale);
  return { units, scale: Math.max(0, scale) };
}

function cents(value: Decimal, rounding: Rounding): bigint {
  if (value.scale <= 2) return value.units * 10n ** BigInt(2 - value.scale);
  const divisor = 10n ** BigInt(value.scale - 2);
  const quotient = value.units / divisor, remainder = value.units % divisor;
  if (!remainder) return quotient;
  if (rounding === "ceil") return quotient + (remainder > 0n ? 1n : 0n);
  if (rounding === "floor") return quotient - (remainder < 0n ? 1n : 0n);
  return quotient + ((remainder < 0n ? -remainder : remainder) * 2n >= divisor ? value.units < 0n ? -1n : 1n : 0n);
}

function amountText(value: bigint): string {
  const absolute = value < 0n ? -value : value;
  return `${value < 0n ? "-" : ""}${absolute / 100n}.${String(absolute % 100n).padStart(2, "0")}`;
}

export function comparePoints(left: PointValue, right: PointValue): number | null {
  const a = decimal(left), b = decimal(right);
  if (!a || !b) return null;
  const scale = Math.max(a.scale, b.scale);
  const difference = a.units * 10n ** BigInt(scale - a.scale) - b.units * 10n ** BigInt(scale - b.scale);
  return difference < 0n ? -1 : difference > 0n ? 1 : 0;
}

/** Fixed two digits everywhere, with grouping; old source amounts remain untouched. */
export function formatPoints(value: PointValue, options: { signed?: boolean; rounding?: Rounding; fallback?: string } = {}): string {
  const parsed = decimal(value);
  if (!parsed) return options.fallback ?? "—";
  const rounded = cents(parsed, options.rounding ?? "half-up");
  // A historical sub-cent debit/credit must not appear to be a free operation.
  const absolute = parsed.units < 0n ? -parsed.units : parsed.units;
  if (absolute && absolute * 100n < 10n ** BigInt(parsed.scale)) return parsed.units < 0n ? ">-0.01" : `${options.signed ? "+" : ""}<0.01`;
  const text = amountText(rounded);
  const [integer, fraction] = text.split(".");
  return `${options.signed && rounded > 0n ? "+" : ""}${integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}.${fraction}`;
}

export function formatPointRange(value: PointValue): string {
  if (typeof value === "string" && value.includes("–")) {
    const parts = value.split("–");
    return parts.length === 2 ? parts.map(part => formatPoints(part)).join("–") : "—";
  }
  return formatPoints(value);
}

/** A readable unit rate is informational and never fed back into billing. */
export function formatPointsPerUnit(value: PointValue, units = 60): string {
  const parsed = decimal(value);
  if (!parsed || !Number.isSafeInteger(units) || units <= 0) return "—";
  return formatPoints(amountText(cents({ ...parsed, units: parsed.units * BigInt(units) }, "half-up")));
}

/** Public preview only: apply existing rates exactly, then ceil the complete amount. */
export function estimateDurationPoints(seconds: number, rate: PointValue, minimum: PointValue = "0", multiplier: PointValue = "1", divisor = 1): string | null {
  const r = decimal(rate), m = decimal(minimum), factor = decimal(multiplier);
  if (!Number.isFinite(seconds) || seconds <= 0 || !r || r.units <= 0n || !m || m.units < 0n || !factor || factor.units <= 0n || !Number.isSafeInteger(divisor) || divisor <= 0) return null;
  const scale = Math.max(r.scale, m.scale);
  const timed = BigInt(Math.ceil(seconds)) * r.units * 10n ** BigInt(scale - r.scale);
  const min = m.units * 10n ** BigInt(scale - m.scale);
  const numerator = (timed > min ? timed : min) * factor.units * 100n;
  const denominator = 10n ** BigInt(scale + factor.scale) * BigInt(divisor);
  return amountText((numerator + denominator - 1n) / denominator);
}

/** Only add complete ranges. A missing quote must not silently lower the total. */
export function batchPointRange(ranges: readonly ({ min: string; max: string } | undefined | null)[]) {
  let low = 0n, high = 0n;
  for (const range of ranges) {
    const a = decimal(range?.min), b = decimal(range?.max);
    if (!a || !b || a.units < 0n || comparePoints(range?.min, range?.max) === 1) return null;
    low += cents(a, "ceil");
    high += cents(b, "ceil");
  }
  if (high === 0n) return "";
  return low === high ? formatPoints(amountText(low)) : formatPoints(amountText(low)) + "–" + formatPoints(amountText(high));
}
