// Figures as the page prints them: signed percentages, dollars, dates in words.

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];

/** 0.0123 -> "+1.23%" (signed unless `signed` is false). */
export function pct(x: number, digits = 2, signed = true): string {
  const s = Math.abs(x * 100).toFixed(digits);
  // a value that rounds to zero is printed without a sign
  if (!signed || Number(s) === 0) return `${Number(s) === 0 ? (0).toFixed(digits) : s}%`;
  return `${x > 0 ? "+" : "−"}${s}%`;
}

/** 1234.5 -> "$1,235"; negative amounts use a minus sign. */
export function usd(x: number, digits = 0): string {
  const s = Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${x < 0 ? "−" : ""}$${s}`;
}

/** A signed plain number: 0.4213 -> "+0.42". */
export function num(x: number, digits = 2): string {
  const s = Math.abs(x).toFixed(digits);
  return `${x < 0 ? "−" : x > 0 ? "+" : ""}${s}`;
}

/** "2026-12-14" -> "14 December 2026". */
export function day(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  return `${d} ${MONTHS[m - 1]} ${y}`;
}

/** A factor's id as words: "gross_profitability" -> "Gross profitability". */
export function factorName(id: string): string {
  const s = id.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}
